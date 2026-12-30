from __future__ import annotations

from typing import Any


class SQLMindError(Exception):
    """Base application error with stable public code and HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INTERNAL_ERROR",
        status_code: int = 500,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details or {}


class ConfigurationError(SQLMindError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="CONFIGURATION_ERROR", status_code=500)


class UnauthorizedDatabaseError(SQLMindError):
    def __init__(self, message: str = "Requested database source is not authorized") -> None:
        super().__init__(message, code="UNAUTHORIZED_DATABASE", status_code=403)


class DatabaseUnavailableError(SQLMindError):
    def __init__(self, message: str = "Database source is unavailable") -> None:
        super().__init__(message, code="DATABASE_UNAVAILABLE", status_code=503)


class UnsafeSQLError(SQLMindError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, code="UNSAFE_SQL", status_code=400, details=details)


class QueryExecutionError(SQLMindError):
    def __init__(self, message: str = "Query execution failed") -> None:
        super().__init__(message, code="QUERY_EXECUTION_FAILED", status_code=400)


class QueryTimeoutError(SQLMindError):
    def __init__(self, message: str = "Query exceeded execution timeout") -> None:
        super().__init__(message, code="QUERY_TIMEOUT", status_code=504)


class ConcurrencyLimitError(SQLMindError):
    def __init__(self, message: str = "Too many concurrent queries; please retry") -> None:
        super().__init__(message, code="CONCURRENCY_LIMIT", status_code=429)


class ProviderError(SQLMindError):
    def __init__(
        self,
        message: str = "SQL generation provider failed",
        *,
        code: str = "PROVIDER_ERROR",
        status_code: int = 502,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)


class MalformedProviderResponseError(ProviderError):
    def __init__(self, message: str = "SQL generation provider returned malformed output") -> None:
        super().__init__(message, code="MALFORMED_PROVIDER_RESPONSE", status_code=502)


class UnsupportedQuestionError(SQLMindError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="UNSUPPORTED_QUESTION", status_code=422)
