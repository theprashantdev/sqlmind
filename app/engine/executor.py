from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.core.errors import (
    ConcurrencyLimitError,
    DatabaseUnavailableError,
    QueryExecutionError,
    QueryTimeoutError,
)
from app.engine.safety import ALLOWED_SQLITE_FUNCTIONS

_SQLITE_RECURSIVE_ACTION = getattr(sqlite3, "SQLITE_RECURSIVE", 33)


@dataclass(frozen=True)
class ExecutionResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    execution_ms: int
    truncated: bool
    truncation_reason: str | None


def _make_authorizer(allowed_tables: frozenset[str] | None):
    allowed_lower = {t.lower() for t in allowed_tables} if allowed_tables is not None else None

    def authorizer(
        action: int,
        arg1: str | None,
        arg2: str | None,
        dbname: str | None,
        _source: str | None,
    ) -> int:
        # Block all cross-database access outside main/temp expression evaluation.
        if dbname and dbname.lower() not in {"main"}:
            return sqlite3.SQLITE_DENY

        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_READ:
            if arg1 is None:
                return sqlite3.SQLITE_OK
            table_lower = arg1.lower()
            if table_lower.startswith("sqlite_"):
                return sqlite3.SQLITE_DENY
            if allowed_lower is not None and table_lower not in allowed_lower:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        if action == sqlite3.SQLITE_FUNCTION:
            if arg2 is not None and arg2.lower() in ALLOWED_SQLITE_FUNCTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        if action == _SQLITE_RECURSIVE_ACTION:
            return sqlite3.SQLITE_DENY

        # Default-deny: INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, ATTACH, DETACH,
        # PRAGMA, VACUUM, REINDEX, ANALYZE, TRANSACTION, SAVEPOINT, etc.
        return sqlite3.SQLITE_DENY

    return authorizer


def _serialize_cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray)):
        return f"<blob:{len(value)} bytes>"
    return str(value)


def _json_utf8_byte_length(value: Any) -> int:
    """Return compact JSON UTF-8 byte length matching Starlette JSONResponse encoding."""
    return len(
        json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def execute_sqlite_readonly(
    db_path: Path,
    sql: str,
    *,
    allowed_tables: frozenset[str] | None = None,
    connect_timeout_seconds: float = 5.0,
    query_timeout_seconds: float = 2.0,
    max_rows: int = 100,
    max_response_bytes: int = 262_144,
    progress_interval_ops: int = 1_000,
) -> ExecutionResult:
    """Execute a SQL statement with defense-in-depth SQLite read-only enforcement & cancellation.

    `max_response_bytes` caps the UTF-8 byte length of the compact JSON-serialized `rows` array
    (`json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")`), matching
    FastAPI/Starlette `JSONResponse` wire encoding (brackets, comma delimiters, column keys, JSON
    escaping, and UTF-8 bytes of serialized cell values). Outer HTTP envelope metadata (`question`,
    `sql`, `explanation`, `columns`, `validation`, `execution_ms`, etc.) is outside this budget.

    Rows are streamed via `cursor.fetchone()` and checked uniformly starting with the first row
    so large batches are not fetched unnecessarily. If even the first row exceeds
    `max_response_bytes`, `rows` is empty with `truncated=True` and
    `truncation_reason="max_response_bytes"`.
    """
    resolved = db_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise DatabaseUnavailableError("Database file is not available")

    encoded = quote(str(resolved), safe="/:")
    uri = f"file:{encoded}?mode=ro"
    conn: sqlite3.Connection | None = None
    start = time.monotonic()
    deadline = start + query_timeout_seconds
    timed_out = False

    def progress_handler() -> int:
        nonlocal timed_out
        if time.monotonic() >= deadline:
            timed_out = True
            return 1
        return 0

    try:
        conn = sqlite3.connect(
            uri,
            uri=True,
            timeout=connect_timeout_seconds,
            isolation_level=None,
            check_same_thread=True,
        )
        if hasattr(conn, "enable_load_extension"):
            conn.enable_load_extension(False)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.set_authorizer(_make_authorizer(allowed_tables))
        conn.set_progress_handler(progress_handler, progress_interval_ops)

        cursor = conn.execute(sql)
        if cursor.description is None:
            raise QueryExecutionError("Statement did not produce a readable result set")

        columns = [col[0] for col in cursor.description]
        rows: list[dict[str, Any]] = []
        used_bytes = 2  # []
        truncated = False
        truncation_reason: str | None = None

        while len(rows) < max_rows:
            raw_row = cursor.fetchone()
            if raw_row is None:
                break
            row_dict = {col: _serialize_cell(val) for col, val in zip(columns, raw_row)}
            delimiter_bytes = 1 if rows else 0  # ',' separates subsequent rows only
            row_bytes = _json_utf8_byte_length(row_dict)
            if used_bytes + delimiter_bytes + row_bytes > max_response_bytes:
                truncated = True
                truncation_reason = "max_response_bytes"
                break
            rows.append(row_dict)
            used_bytes += delimiter_bytes + row_bytes

        if not truncated and len(rows) == max_rows and cursor.fetchone() is not None:
            truncated = True
            truncation_reason = "max_rows"

        elapsed_ms = int((time.monotonic() - start) * 1000)
        return ExecutionResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            execution_ms=elapsed_ms,
            truncated=truncated,
            truncation_reason=truncation_reason,
        )
    except QueryExecutionError:
        raise
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if timed_out or "interrupted" in msg:
            raise QueryTimeoutError(
                f"Query cancelled after exceeding {query_timeout_seconds:.2f}s execution deadline"
            ) from exc
        if "not authorized" in msg:
            raise QueryExecutionError("Database authorizer denied the requested operation") from exc
        if "readonly" in msg or "read-only" in msg:
            raise QueryExecutionError("Database rejected write operation in read-only mode") from exc
        raise QueryExecutionError("Database could not execute the query") from exc
    except sqlite3.DatabaseError as exc:
        if "not authorized" in str(exc).lower():
            raise QueryExecutionError("Database authorizer denied the requested operation") from exc
        raise QueryExecutionError("Database error while executing query") from exc
    finally:
        if conn is not None:
            try:
                conn.set_progress_handler(None, 0)
            except sqlite3.Error:
                pass
            try:
                conn.set_authorizer(None)
            except sqlite3.Error:
                pass
            conn.close()


class BoundedAsyncExecutor:
    """Runs synchronous SQLite operations off the FastAPI event loop with bounded concurrency.

    Semaphore capacity is released only when the submitted executor future actually completes
    (not merely when an awaiting coroutine is cancelled), preventing cancelled callers from
    allowing unbounded outstanding or queued database work.
    """

    def __init__(self, *, max_concurrency: int = 4, wait_seconds: float = 2.0) -> None:
        self._max_concurrency = max_concurrency
        self._wait_seconds = wait_seconds
        self._pool = ThreadPoolExecutor(max_workers=max_concurrency, thread_name_prefix="sqlmind-db")
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self._wait_seconds)
        except asyncio.TimeoutError as exc:
            raise ConcurrencyLimitError() from exc

        loop = asyncio.get_running_loop()
        released = False

        def release_once() -> None:
            nonlocal released
            if not released:
                released = True
                self._semaphore.release()

        def on_done(fut: Future[Any]) -> None:
            if not fut.cancelled():
                fut.exception()
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(release_once)
            except RuntimeError:
                pass

        try:
            future = self._pool.submit(fn, *args, **kwargs)
        except BaseException:
            release_once()
            raise

        future.add_done_callback(on_done)
        wrapped = asyncio.wrap_future(future, loop=loop)
        try:
            return await wrapped
        finally:
            if future.done():
                release_once()

    def shutdown(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=False)
