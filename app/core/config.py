from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from dotenv import load_dotenv

from app.core.errors import ConfigurationError


@dataclass(frozen=True)
class DatabaseSourceConfig:
    id: str
    path: str
    dialect: str = "sqlite"
    description: str = "Authorized read-only SQLite database"


@dataclass(frozen=True)
class Settings:
    provider_mode: str = "offline"  # "offline" | "openrouter"
    openrouter_api_key: str = ""
    openrouter_model: str = "openai/gpt-4o-mini"
    provider_timeout_seconds: float = 20.0
    max_rows: int = 100
    # Cap on compact UTF-8 JSON bytes of the serialized `rows` array (excluding HTTP envelope metadata).
    max_response_bytes: int = 262_144
    max_query_length: int = 4_000
    max_schema_tables: int = 50
    max_schema_columns_per_table: int = 100
    max_schema_chars: int = 16_000
    connect_timeout_seconds: float = 5.0
    query_timeout_seconds: float = 2.0
    max_concurrency: int = 4
    concurrency_wait_seconds: float = 2.0
    default_source_id: str = "sample"
    sample_db_path: str = "data/sample.db"
    cors_origins: tuple[str, ...] = ("http://localhost:8000", "http://127.0.0.1:8000")
    log_level: str = "INFO"
    database_sources: tuple[DatabaseSourceConfig, ...] = field(default_factory=tuple)


def _parse_int(env: Mapping[str, str], name: str, default: int, min_val: int, max_val: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if not (min_val <= value <= max_val):
        raise ConfigurationError(f"{name} must be between {min_val} and {max_val}")
    return value


def _parse_float(
    env: Mapping[str, str], name: str, default: float, min_val: float, max_val: float
) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc
    if not (min_val <= value <= max_val):
        raise ConfigurationError(f"{name} must be between {min_val} and {max_val}")
    return value


def _parse_sources(env: Mapping[str, str], sample_db_path: str) -> tuple[DatabaseSourceConfig, ...]:
    raw_json = env.get("SQLMIND_DATABASES", "").strip()
    if not raw_json:
        return (
            DatabaseSourceConfig(
                id="sample",
                path=str(Path(sample_db_path)),
                dialect="sqlite",
                description="Built-in synthetic commerce SQLite database (read-only)",
            ),
        )
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ConfigurationError("SQLMIND_DATABASES must be valid JSON") from exc

    if not isinstance(parsed, list) or not parsed:
        raise ConfigurationError("SQLMIND_DATABASES must be a non-empty JSON list")

    sources: list[DatabaseSourceConfig] = []
    seen_ids: set[str] = set()
    for item in parsed:
        if not isinstance(item, dict):
            raise ConfigurationError("Each entry in SQLMIND_DATABASES must be an object")
        source_id = str(item.get("id", "")).strip()
        path = str(item.get("path", "")).strip()
        dialect = str(item.get("dialect", "sqlite")).strip().lower()
        description = str(item.get("description", "Authorized read-only database")).strip()
        if not source_id or not source_id.replace("_", "").replace("-", "").isalnum():
            raise ConfigurationError("Database source id must be alphanumeric with '-' or '_'")
        if source_id in seen_ids:
            raise ConfigurationError(f"Duplicate database source id: {source_id}")
        if dialect != "sqlite":
            raise ConfigurationError(
                f"Unsupported dialect '{dialect}' for source '{source_id}'; only 'sqlite' is verified"
            )
        if not path:
            raise ConfigurationError(f"Database source '{source_id}' is missing a path")
        seen_ids.add(source_id)
        sources.append(
            DatabaseSourceConfig(
                id=source_id,
                path=path,
                dialect=dialect,
                description=description,
            )
        )
    return tuple(sources)


def load_settings(env: Mapping[str, str] | None = None, *, load_env_file: bool = True) -> Settings:
    if env is None:
        if load_env_file:
            load_dotenv()
        env = os.environ

    provider_mode = env.get("SQLMIND_PROVIDER", "offline").strip().lower() or "offline"
    if provider_mode not in {"offline", "openrouter"}:
        raise ConfigurationError("SQLMIND_PROVIDER must be 'offline' or 'openrouter'")

    api_key = env.get("OPENROUTER_API_KEY", "").strip()
    if provider_mode == "openrouter" and not api_key:
        raise ConfigurationError(
            "OPENROUTER_API_KEY is required when SQLMIND_PROVIDER=openrouter"
        )

    sample_db_path = env.get("SAMPLE_DB_PATH", "data/sample.db").strip() or "data/sample.db"
    sources = _parse_sources(env, sample_db_path)
    default_source_id = env.get("DEFAULT_DATABASE_ID", sources[0].id).strip() or sources[0].id
    if default_source_id not in {s.id for s in sources}:
        raise ConfigurationError(
            f"DEFAULT_DATABASE_ID '{default_source_id}' is not present in authorized sources"
        )

    raw_cors = env.get("CORS_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000")
    cors_origins = tuple(origin.strip() for origin in raw_cors.split(",") if origin.strip())

    log_level = env.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigurationError("LOG_LEVEL must be DEBUG, INFO, WARNING, or ERROR")

    return Settings(
        provider_mode=provider_mode,
        openrouter_api_key=api_key,
        openrouter_model=env.get("OPENROUTER_MODEL", "openai/gpt-4o-mini").strip()
        or "openai/gpt-4o-mini",
        provider_timeout_seconds=_parse_float(env, "PROVIDER_TIMEOUT", 20.0, 1.0, 120.0),
        max_rows=_parse_int(env, "MAX_ROWS", 100, 1, 5_000),
        max_response_bytes=_parse_int(env, "MAX_RESPONSE_BYTES", 262_144, 1_024, 5_242_880),
        max_query_length=_parse_int(env, "MAX_QUERY_LENGTH", 4_000, 100, 20_000),
        max_schema_tables=_parse_int(env, "MAX_SCHEMA_TABLES", 50, 1, 200),
        max_schema_columns_per_table=_parse_int(env, "MAX_SCHEMA_COLUMNS", 100, 1, 500),
        max_schema_chars=_parse_int(env, "MAX_SCHEMA_CHARS", 16_000, 500, 100_000),
        connect_timeout_seconds=_parse_float(env, "CONNECT_TIMEOUT", 5.0, 0.1, 30.0),
        query_timeout_seconds=_parse_float(env, "QUERY_TIMEOUT", 2.0, 0.05, 30.0),
        max_concurrency=_parse_int(env, "MAX_CONCURRENCY", 4, 1, 32),
        concurrency_wait_seconds=_parse_float(env, "CONCURRENCY_WAIT_SECONDS", 2.0, 0.1, 30.0),
        default_source_id=default_source_id,
        sample_db_path=sample_db_path,
        cors_origins=cors_origins,
        log_level=log_level,
        database_sources=sources,
    )
