from pathlib import Path
from unittest.mock import patch

import pytest

from app.core.errors import DatabaseUnavailableError, QueryExecutionError, QueryTimeoutError
from app.engine.executor import execute_sqlite_readonly
from app.engine.introspector import introspect_schema

ALLOWED = frozenset({"customers", "products", "orders", "payments"})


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
