from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.core.config import DatabaseSourceConfig
from app.core.errors import DatabaseUnavailableError, UnauthorizedDatabaseError


@dataclass(frozen=True)
class AuthorizedDatabase:
    id: str
    dialect: str
    resolved_path: Path
    description: str


class DatabaseRegistry:
    """Explicit allowlist of authorized read-only database sources."""

    def __init__(self, sources: Iterable[DatabaseSourceConfig]) -> None:
        self._sources: dict[str, DatabaseSourceConfig] = {}
        for source in sources:
            self._sources[source.id] = source

    def list_sources(self) -> list[dict[str, str]]:
        return [
            {
                "id": source.id,
                "dialect": source.dialect,
                "description": source.description,
                "access_mode": "read_only",
            }
            for source in self._sources.values()
        ]

    def resolve(self, source_id: str) -> AuthorizedDatabase:
        config = self._sources.get(source_id)
        if config is None:
            raise UnauthorizedDatabaseError(
                f"Database source '{source_id}' is not in the authorized registry"
            )
        if config.dialect != "sqlite":
            raise UnauthorizedDatabaseError(
                f"Dialect '{config.dialect}' is not enabled in this deployment"
            )
        resolved = Path(config.path).expanduser().resolve()
        if not resolved.exists() or not resolved.is_file():
            raise DatabaseUnavailableError(
                f"Authorized database source '{source_id}' file is not available"
            )
        return AuthorizedDatabase(
            id=config.id,
            dialect=config.dialect,
            resolved_path=resolved,
            description=config.description,
        )
