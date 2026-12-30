from __future__ import annotations

from typing import Any

from app.core.config import Settings
from app.core.errors import UnsafeSQLError
from app.core.logging import StructuredLogger
from app.engine.executor import BoundedAsyncExecutor, execute_sqlite_readonly
from app.engine.generator import SQLGeneratorProvider
from app.engine.introspector import introspect_schema, schema_to_prompt_text
from app.engine.registry import DatabaseRegistry
from app.engine.safety import validate_sql


class SQLMindService:
    """Orchestrates: question -> authorized schema -> generation -> validation -> execution."""

    def __init__(
        self,
        *,
        settings: Settings,
        registry: DatabaseRegistry,
        provider: SQLGeneratorProvider,
        executor: BoundedAsyncExecutor,
        logger: StructuredLogger,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._provider = provider
        self._executor = executor
        self._logger = logger

    def list_databases(self) -> list[dict[str, str]]:
        return self._registry.list_sources()

    async def get_schema(self, source_id: str) -> dict[str, Any]:
        db = self._registry.resolve(source_id)
        schema_info = await self._executor.run(
            introspect_schema,
            db.resolved_path,
            connect_timeout_seconds=self._settings.connect_timeout_seconds,
            max_tables=self._settings.max_schema_tables,
            max_columns_per_table=self._settings.max_schema_columns_per_table,
        )
        return {
            "source_id": db.id,
            "dialect": db.dialect,
            **schema_info,
        }

    async def run_question(
        self,
        question: str,
        source_id: str,
        *,
        max_rows_override: int | None = None,
        query_timeout_override: float | None = None,
    ) -> dict[str, Any]:
        db = self._registry.resolve(source_id)
        schema_info = await self._executor.run(
            introspect_schema,
            db.resolved_path,
            connect_timeout_seconds=self._settings.connect_timeout_seconds,
            max_tables=self._settings.max_schema_tables,
            max_columns_per_table=self._settings.max_schema_columns_per_table,
        )
        allowed_tables = frozenset(schema_info["tables"].keys())
        schema_text = schema_to_prompt_text(
            schema_info, max_chars=self._settings.max_schema_chars
        )

        generated = await self._provider.generate(question, schema_text, dialect=db.dialect)

        validation = validate_sql(
            generated.sql,
            dialect=db.dialect,
            allowed_tables=allowed_tables,
            max_query_length=self._settings.max_query_length,
        )
        if not validation.is_safe:
            self._logger.warning(
                "Blocked unsafe or invalid SQL",
                {
                    "source_id": db.id,
                    "provider_mode": generated.provider_mode,
                    "reason": validation.reason,
                },
            )
            raise UnsafeSQLError(
                f"SQL validation rejected the query: {validation.reason}",
                details={
                    "sql": generated.sql[:500],
                    "validation": {
                        "is_safe": False,
                        "reason": validation.reason,
                        "dialect": validation.dialect,
                    },
                },
            )

        effective_max_rows = (
            min(max_rows_override, self._settings.max_rows)
            if max_rows_override is not None
            else self._settings.max_rows
        )
        effective_timeout = (
            min(query_timeout_override, self._settings.query_timeout_seconds)
            if query_timeout_override is not None
            else self._settings.query_timeout_seconds
        )

        result = await self._executor.run(
            execute_sqlite_readonly,
            db.resolved_path,
            validation.normalized_sql,
            allowed_tables=allowed_tables,
            connect_timeout_seconds=self._settings.connect_timeout_seconds,
            query_timeout_seconds=effective_timeout,
            max_rows=effective_max_rows,
            max_response_bytes=self._settings.max_response_bytes,
        )

        self._logger.info(
            "Executed validated read-only query",
            {
                "source_id": db.id,
                "provider_mode": generated.provider_mode,
                "row_count": result.row_count,
                "truncated": result.truncated,
                "execution_ms": result.execution_ms,
                "tables": list(validation.referenced_tables),
            },
        )

        return {
            "question": question,
            "source_id": db.id,
            "dialect": db.dialect,
            "provider_mode": generated.provider_mode,
            "provider_note": generated.provider_note,
            "explanation": generated.explanation,
            "sql": validation.normalized_sql,
            "referenced_tables": list(validation.referenced_tables),
            "referenced_columns": list(validation.referenced_columns),
            "validation": {
                "is_safe": True,
                "reason": "ok",
                "dialect": validation.dialect,
                "has_cte": validation.has_cte,
                "has_subquery": validation.has_subquery,
            },
            "columns": result.columns,
            "rows": result.rows,
            "row_count": result.row_count,
            "truncated": result.truncated,
            "truncation_reason": result.truncation_reason,
            "execution_ms": result.execution_ms,
        }
