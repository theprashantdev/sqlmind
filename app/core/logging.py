from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

_SENSITIVE_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "openrouter_api_key",
    "password",
    "secret",
    "token",
    "database_url",
    "connection_string",
}

_REDACT_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{6,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{8,}"), "[REDACTED]"),
    (re.compile(r"(postgres(?:ql)?|mysql|mariadb)://[^\s'\"<>]+", re.IGNORECASE), r"\1://[REDACTED]"),
]

_MAX_STR_LEN = 500


def redact_text(value: str, secrets: tuple[str, ...] = ()) -> str:
    out = value
    for secret in secrets:
        if len(secret) >= 6 and secret in out:
            out = out.replace(secret, "[REDACTED]")
    for pattern, replacement in _REDACT_PATTERNS:
        out = pattern.sub(replacement, out)
    if len(out) > _MAX_STR_LEN:
        return f"{out[:_MAX_STR_LEN]}...[truncated]"
    return out


def sanitize_context(value: Any, secrets: tuple[str, ...] = (), depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_text(value, secrets)
    if depth >= 4:
        return "[MaxDepth]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in list(value.items())[:30]:
            key = str(k)
            if key.lower() in _SENSITIVE_KEYS:
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = sanitize_context(v, secrets, depth + 1)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [sanitize_context(item, secrets, depth + 1) for item in value[:20]]
    return redact_text(str(value), secrets)


class StructuredLogger:
    def __init__(
        self,
        name: str = "sqlmind",
        *,
        secrets: tuple[str, ...] = (),
        level: str = "INFO",
    ) -> None:
        self._logger = logging.getLogger(name)
        self._secrets = tuple(s for s in secrets if s and len(s) >= 6)
        self._level = getattr(logging, level.upper(), logging.INFO)
        if not self._logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._logger.addHandler(handler)
        self._logger.setLevel(self._level)
        self._logger.propagate = False

    def _emit(self, level: int, message: str, context: dict[str, Any] | None = None) -> None:
        if not self._logger.isEnabledFor(level):
            return
        entry: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": logging.getLevelName(level),
            "message": redact_text(message, self._secrets),
        }
        if context:
            entry["context"] = sanitize_context(context, self._secrets)
        self._logger.log(level, json.dumps(entry))

    def info(self, message: str, context: dict[str, Any] | None = None) -> None:
        self._emit(logging.INFO, message, context)

    def warning(self, message: str, context: dict[str, Any] | None = None) -> None:
        self._emit(logging.WARNING, message, context)

    def error(self, message: str, context: dict[str, Any] | None = None) -> None:
        self._emit(logging.ERROR, message, context)
