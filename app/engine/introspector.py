from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.core.errors import DatabaseUnavailableError


def _open_readonly_sqlite(db_path: Path, connect_timeout_seconds: float) -> sqlite3.Connection:
    resolved = db_path.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise DatabaseUnavailableError("Database file is not available")
    encoded = quote(str(resolved), safe="/:")
    uri = f"file:{encoded}?mode=ro"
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
    return conn


def _quote_ident(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def introspect_schema(
    db_path: Path,
    *,
    connect_timeout_seconds: float = 5.0,
    max_tables: int = 50,
    max_columns_per_table: int = 100,
) -> dict[str, Any]:
    """Introspect tables, columns, primary keys, and foreign keys from a read-only SQLite DB."""
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly_sqlite(db_path, connect_timeout_seconds)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name LIMIT ?",
            (max_tables + 1,),
        )
        all_tables = [row[0] for row in cursor.fetchall()]
        truncated_tables = len(all_tables) > max_tables
        table_names = all_tables[:max_tables]

        schema: dict[str, Any] = {}
        for table_name in table_names:
            quoted = _quote_ident(table_name)
            col_rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
            columns = [
                {
                    "name": row[1],
                    "type": str(row[2] or "ANY"),
                    "nullable": row[3] == 0,
                    "primary_key": row[5] > 0,
                }
                for row in col_rows[:max_columns_per_table]
            ]
            fk_rows = conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
            foreign_keys = [
                {
                    "column": fk[3],
                    "references_table": fk[2],
                    "references_column": fk[4],
                }
                for fk in fk_rows
            ]
            schema[table_name] = {
                "columns": columns,
                "foreign_keys": foreign_keys,
                "columns_truncated": len(col_rows) > max_columns_per_table,
            }

        return {
            "tables": schema,
            "table_count": len(schema),
            "tables_truncated": truncated_tables,
        }
    except DatabaseUnavailableError:
        raise
    except sqlite3.Error as exc:
        raise DatabaseUnavailableError("Failed to introspect database schema") from exc
    finally:
        if conn is not None:
            conn.close()


def schema_to_prompt_text(schema_info: dict[str, Any], *, max_chars: int = 16_000) -> str:
    """Format introspected schema into bounded prompt text for SQL generation."""
    tables = schema_info.get("tables", {})
    lines: list[str] = []
    total = 0

    for table_name, meta in tables.items():
        cols = ", ".join(
            f"{c['name']} ({c['type']}{' PK' if c.get('primary_key') else ''})"
            for c in meta.get("columns", [])
        )
        block_lines = [f"Table: {table_name}", f"  Columns: {cols}"]
        for fk in meta.get("foreign_keys", []):
            block_lines.append(
                f"  FK: {fk['column']} -> {fk['references_table']}.{fk['references_column']}"
            )
        block = "\n".join(block_lines) + "\n"
        if total + len(block) > max_chars:
            lines.append("... [schema truncated at configured limit]")
            break
        lines.append(block.rstrip("\n"))
        total += len(block)

    return "\n".join(lines)
