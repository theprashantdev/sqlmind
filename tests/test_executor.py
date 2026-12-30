import asyncio
import json
import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.errors import (
    ConcurrencyLimitError,
    DatabaseUnavailableError,
    QueryExecutionError,
    QueryTimeoutError,
)
from app.engine.executor import BoundedAsyncExecutor, execute_sqlite_readonly
from app.engine.introspector import introspect_schema

ALLOWED = frozenset({"customers", "products", "orders", "payments"})


def _rows_json_bytes(rows: list[dict[str, object]]) -> int:
    return len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _make_notes_db(db_path: Path, values: list[str]) -> Path:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany(
            "INSERT INTO notes (id, body) VALUES (?, ?)",
            [(idx, val) for idx, val in enumerate(values, start=1)],
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


class _CountingCursor:
    def __init__(self, real_cursor: sqlite3.Cursor) -> None:
        self._real = real_cursor
        self.fetchone_calls = 0
        self.fetchmany_calls = 0

    @property
    def description(self):
        return self._real.description

    def fetchone(self):
        self.fetchone_calls += 1
        return self._real.fetchone()

    def fetchmany(self, size: int | None = None):
        self.fetchmany_calls += 1
        return self._real.fetchmany() if size is None else self._real.fetchmany(size)


class _CountingConnProxy:
    def __init__(self, real_conn: sqlite3.Connection) -> None:
        self._real = real_conn
        self.last_cursor: _CountingCursor | None = None

    def enable_load_extension(self, flag: bool) -> None:
        self._real.enable_load_extension(flag)

    def set_authorizer(self, fn) -> None:
        self._real.set_authorizer(fn)

    def set_progress_handler(self, fn, n: int) -> None:
        self._real.set_progress_handler(fn, n)

    def execute(self, sql: str):
        cur = self._real.execute(sql)
        if sql.startswith("SELECT"):
            self.last_cursor = _CountingCursor(cur)
            return self.last_cursor
        return cur

    def close(self) -> None:
        self._real.close()


def test_database_level_write_protection_even_when_validator_bypassed(sample_db_path: Path):
    # Bypass app.engine.safety completely and pass unsafe SQL directly to SQLite executor.
    with pytest.raises(QueryExecutionError):
        execute_sqlite_readonly(
            sample_db_path,
            "DELETE FROM customers WHERE id = 1",
            allowed_tables=ALLOWED,
        )
    with pytest.raises(QueryExecutionError):
        execute_sqlite_readonly(
            sample_db_path,
            "ATTACH DATABASE ':memory:' AS extra",
            allowed_tables=ALLOWED,
        )
    with pytest.raises(QueryExecutionError):
        execute_sqlite_readonly(
            sample_db_path,
            "SELECT * FROM sqlite_master",
            allowed_tables=ALLOWED,
        )
    with pytest.raises(QueryExecutionError):
        execute_sqlite_readonly(
            sample_db_path,
            "SELECT randomblob(100000)",
            allowed_tables=ALLOWED,
        )

    # Confirm customer row count is completely unchanged.
    res = execute_sqlite_readonly(
        sample_db_path,
        "SELECT COUNT(*) AS cnt FROM customers",
        allowed_tables=ALLOWED,
    )
    assert res.rows == [{"cnt": 6}]


def test_real_query_cancellation_via_progress_handler(sample_db_path: Path):
    expensive_sql = (
        "SELECT COUNT(*) AS c FROM orders a CROSS JOIN orders b CROSS JOIN orders c CROSS JOIN orders d"
    )
    with pytest.raises(QueryTimeoutError):
        execute_sqlite_readonly(
            sample_db_path,
            expensive_sql,
            allowed_tables=ALLOWED,
            query_timeout_seconds=0.1,
            progress_interval_ops=200,
        )


def test_row_and_response_byte_truncation(sample_db_path: Path):
    row_res = execute_sqlite_readonly(
        sample_db_path,
        "SELECT id, status FROM orders ORDER BY id",
        allowed_tables=ALLOWED,
        max_rows=5,
    )
    assert row_res.row_count == 5
    assert row_res.truncated is True
    assert row_res.truncation_reason == "max_rows"

    byte_res = execute_sqlite_readonly(
        sample_db_path,
        "SELECT id, customer_id, product_id, status, order_date FROM orders ORDER BY id",
        allowed_tables=ALLOWED,
        max_rows=100,
        max_response_bytes=180,
    )
    assert byte_res.truncated is True
    assert byte_res.truncation_reason == "max_response_bytes"
    assert byte_res.row_count < 100
    assert _rows_json_bytes(byte_res.rows) <= 180


def test_oversized_first_row_rejected_and_fetches_only_one_row(tmp_path: Path):
    db_path = _make_notes_db(tmp_path / "notes.db", ["x" * 2000, "small", "tiny"])
    real_connect = sqlite3.connect
    proxy_holder: list[_CountingConnProxy] = []

    def tracking_connect(*args, **kwargs):
        proxy = _CountingConnProxy(real_connect(*args, **kwargs))
        proxy_holder.append(proxy)
        return proxy

    with patch("app.engine.executor.sqlite3.connect", side_effect=tracking_connect):
        res = execute_sqlite_readonly(
            db_path,
            "SELECT id, body FROM notes ORDER BY id",
            allowed_tables=frozenset({"notes"}),
            max_rows=100,
            max_response_bytes=120,
        )

    assert res.rows == []
    assert res.row_count == 0
    assert res.truncated is True
    assert res.truncation_reason == "max_response_bytes"
    assert _rows_json_bytes(res.rows) == 2
    assert len(proxy_holder) == 1
    assert proxy_holder[0].last_cursor is not None
    assert proxy_holder[0].last_cursor.fetchmany_calls == 0
    assert proxy_holder[0].last_cursor.fetchone_calls == 1


def test_oversized_subsequent_row_preserves_prior_rows_and_stops_fetching(tmp_path: Path):
    db_path = _make_notes_db(tmp_path / "notes.db", ["aa", "bb", "z" * 500, "dd"])
    expected_two = [{"id": 1, "body": "aa"}, {"id": 2, "body": "bb"}]
    budget = _rows_json_bytes(expected_two)
    real_connect = sqlite3.connect
    proxy_holder: list[_CountingConnProxy] = []

    def tracking_connect(*args, **kwargs):
        proxy = _CountingConnProxy(real_connect(*args, **kwargs))
        proxy_holder.append(proxy)
        return proxy

    with patch("app.engine.executor.sqlite3.connect", side_effect=tracking_connect):
        res = execute_sqlite_readonly(
            db_path,
            "SELECT id, body FROM notes ORDER BY id",
            allowed_tables=frozenset({"notes"}),
            max_rows=100,
            max_response_bytes=budget,
        )

    assert res.rows == expected_two
    assert res.row_count == 2
    assert res.truncated is True
    assert res.truncation_reason == "max_response_bytes"
    assert _rows_json_bytes(res.rows) == budget
    assert proxy_holder[0].last_cursor is not None
    assert proxy_holder[0].last_cursor.fetchmany_calls == 0
    assert proxy_holder[0].last_cursor.fetchone_calls == 3


def test_unicode_and_json_escaping_byte_budget(tmp_path: Path):
    tricky = 'café 日本語 😀 "quoted" \\slash\nline\ttab\x01end'
    db_path = _make_notes_db(tmp_path / "unicode.db", [tricky])
    expected = [{"id": 1, "body": tricky}]
    exact_bytes = _rows_json_bytes(expected)

    fit = execute_sqlite_readonly(
        db_path,
        "SELECT id, body FROM notes ORDER BY id",
        allowed_tables=frozenset({"notes"}),
        max_rows=10,
        max_response_bytes=exact_bytes,
    )
    assert fit.rows == expected
    assert fit.truncated is False
    assert fit.truncation_reason is None
    assert _rows_json_bytes(fit.rows) == exact_bytes

    tight = execute_sqlite_readonly(
        db_path,
        "SELECT id, body FROM notes ORDER BY id",
        allowed_tables=frozenset({"notes"}),
        max_rows=10,
        max_response_bytes=exact_bytes - 1,
    )
    assert tight.rows == []
    assert tight.row_count == 0
    assert tight.truncated is True
    assert tight.truncation_reason == "max_response_bytes"


def test_empty_result_set_with_tight_byte_budget(tmp_path: Path):
    db_path = _make_notes_db(tmp_path / "empty.db", ["hello"])
    for budget in (1, 2, 100):
        res = execute_sqlite_readonly(
            db_path,
            "SELECT id, body FROM notes WHERE id = 999",
            allowed_tables=frozenset({"notes"}),
            max_rows=10,
            max_response_bytes=budget,
        )
        assert res.columns == ["id", "body"]
        assert res.rows == []
        assert res.row_count == 0
        assert res.truncated is False
        assert res.truncation_reason is None
        assert _rows_json_bytes(res.rows) == 2


def test_exact_byte_budget_boundaries(tmp_path: Path):
    values = ["one", "two", "three"]
    db_path = _make_notes_db(tmp_path / "bounds.db", values)
    expected_rows = [{"id": idx, "body": val} for idx, val in enumerate(values, start=1)]
    b1 = _rows_json_bytes(expected_rows[:1])
    b2 = _rows_json_bytes(expected_rows[:2])
    b3 = _rows_json_bytes(expected_rows[:3])

    cases = [
        (b1 - 1, 0, True, "max_response_bytes"),
        (b1, 1, True, "max_response_bytes"),
        (b2 - 1, 1, True, "max_response_bytes"),
        (b2, 2, True, "max_response_bytes"),
        (b3 - 1, 2, True, "max_response_bytes"),
        (b3, 3, False, None),
    ]
    for budget, exp_count, exp_truncated, exp_reason in cases:
        res = execute_sqlite_readonly(
            db_path,
            "SELECT id, body FROM notes ORDER BY id",
            allowed_tables=frozenset({"notes"}),
            max_rows=10,
            max_response_bytes=budget,
        )
        assert res.row_count == exp_count, f"budget={budget}"
        assert res.rows == expected_rows[:exp_count]
        assert res.truncated is exp_truncated
        assert res.truncation_reason == exp_reason
        assert _rows_json_bytes(res.rows) <= budget

    row_capped = execute_sqlite_readonly(
        db_path,
        "SELECT id, body FROM notes ORDER BY id",
        allowed_tables=frozenset({"notes"}),
        max_rows=2,
        max_response_bytes=b3,
    )
    assert row_capped.row_count == 2
    assert row_capped.truncated is True
    assert row_capped.truncation_reason == "max_rows"


@pytest.mark.asyncio
async def test_bounded_executor_normal_and_exception_slot_recovery():
    executor = BoundedAsyncExecutor(max_concurrency=1, wait_seconds=0.2)
    try:
        assert await executor.run(lambda x: x * 2, 21) == 42

        def boom():
            raise RuntimeError("worker failure")

        with pytest.raises(RuntimeError, match="worker failure"):
            await executor.run(boom)

        assert await executor.run(lambda: "recovered") == "recovered"
    finally:
        executor.shutdown()


@pytest.mark.asyncio
async def test_bounded_executor_cancellation_holds_slot_until_thread_exits():
    executor = BoundedAsyncExecutor(max_concurrency=1, wait_seconds=0.1)
    started_1 = threading.Event()
    release_1 = threading.Event()
    other_started = threading.Event()

    def slow_job():
        started_1.set()
        release_1.wait(timeout=5.0)
        return "job1"

    def other_job():
        other_started.set()
        return "other"

    try:
        task1 = asyncio.create_task(executor.run(slow_job))
        assert await asyncio.to_thread(started_1.wait, 2.0)

        # Cancel task1 while slow_job is still blocked inside the worker thread.
        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task1

        # Subsequent callers must NOT acquire capacity or queue work while slow_job runs.
        for _ in range(2):
            with pytest.raises(ConcurrencyLimitError):
                await executor.run(other_job)
        assert other_started.is_set() is False

        # Once slow_job exits, capacity recovers automatically.
        release_1.set()
        assert await _wait_for_slot_recovery(executor, other_job) == "other"
        assert other_started.is_set() is True
    finally:
        release_1.set()
        executor.shutdown()


async def _wait_for_slot_recovery(executor: BoundedAsyncExecutor, fn):
    # Give the event loop a bounded window to process call_soon_threadsafe release after thread exit.
    deadline = asyncio.get_running_loop().time() + 2.0
    while True:
        try:
            return await executor.run(fn)
        except ConcurrencyLimitError:
            if asyncio.get_running_loop().time() >= deadline:
                raise
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_bounded_executor_cancelled_waiter_resumes_and_exception_recovers():
    executor = BoundedAsyncExecutor(max_concurrency=1, wait_seconds=2.0)
    started_1 = threading.Event()
    release_1 = threading.Event()
    started_2 = threading.Event()

    def failing_job():
        started_1.set()
        release_1.wait(timeout=5.0)
        raise RuntimeError("cancelled worker boom")

    def next_job():
        started_2.set()
        return "job2"

    try:
        task1 = asyncio.create_task(executor.run(failing_job))
        assert await asyncio.to_thread(started_1.wait, 2.0)

        task1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task1

        task2 = asyncio.create_task(executor.run(next_job))
        assert await asyncio.to_thread(started_2.wait, 0.1) is False

        release_1.set()
        assert await task2 == "job2"
        assert started_2.is_set() is True
        assert await executor.run(lambda: "post-recovery") == "post-recovery"
    finally:
        release_1.set()
        executor.shutdown()


def test_schema_introspection_real_and_cleanup_on_failure(sample_db_path: Path, tmp_path: Path):
    info = introspect_schema(sample_db_path)
    assert set(info["tables"].keys()) == {"customers", "orders", "payments", "products"}
    assert info["tables"]["orders"]["foreign_keys"]

    missing = tmp_path / "missing.db"
    with pytest.raises(DatabaseUnavailableError):
        introspect_schema(missing)

    # Verify close() is called even when execute() raises inside introspect_schema.
    closed = {"called": False}

    class BrokenConn:
        def enable_load_extension(self, _flag: bool) -> None:
            return None

        def execute(self, sql: str, _params=()):
            if "sqlite_master" in sql:
                raise __import__("sqlite3").OperationalError("simulated read error")
            return self

        def close(self) -> None:
            closed["called"] = True

    with patch("app.engine.introspector.sqlite3.connect", return_value=BrokenConn()):
        with pytest.raises(DatabaseUnavailableError):
            introspect_schema(sample_db_path)
    assert closed["called"] is True


def test_connection_released_after_execution_error(sample_db_path: Path):
    closed = {"called": False}

    class FailingExecConn:
        def enable_load_extension(self, _flag: bool) -> None:
            return None

        def set_authorizer(self, _fn) -> None:
            return None

        def set_progress_handler(self, _fn, _n: int) -> None:
            return None

        def execute(self, sql: str, _params=()):
            if sql.startswith("SELECT"):
                raise __import__("sqlite3").OperationalError("boom")
            return self

        def close(self) -> None:
            closed["called"] = True

    with patch("app.engine.executor.sqlite3.connect", return_value=FailingExecConn()):
        with pytest.raises(QueryExecutionError):
            execute_sqlite_readonly(sample_db_path, "SELECT 1", allowed_tables=ALLOWED)
    assert closed["called"] is True
