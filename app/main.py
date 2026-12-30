from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import Settings, load_settings
from app.core.errors import SQLMindError
from app.core.logging import StructuredLogger
from app.engine.executor import BoundedAsyncExecutor
from app.engine.generator import (
    DeterministicOfflineProvider,
    OpenRouterProvider,
    SQLGeneratorProvider,
)
from app.engine.registry import DatabaseRegistry
from app.engine.service import SQLMindService
from app.routes.query import router


def _build_provider(settings: Settings) -> SQLGeneratorProvider:
    if settings.provider_mode == "openrouter":
        return OpenRouterProvider(
            api_key=settings.openrouter_api_key,
            model=settings.openrouter_model,
            timeout_seconds=settings.provider_timeout_seconds,
        )
    return DeterministicOfflineProvider()


def create_app(
    *,
    settings: Settings | None = None,
    provider: SQLGeneratorProvider | None = None,
) -> FastAPI:
    resolved_settings = settings or load_settings()
    logger = StructuredLogger(
        "sqlmind",
        secrets=(resolved_settings.openrouter_api_key,),
        level=resolved_settings.log_level,
    )
    registry = DatabaseRegistry(resolved_settings.database_sources)
    resolved_provider = provider or _build_provider(resolved_settings)
    executor = BoundedAsyncExecutor(
        max_concurrency=resolved_settings.max_concurrency,
        wait_seconds=resolved_settings.concurrency_wait_seconds,
    )
    service = SQLMindService(
        settings=resolved_settings,
        registry=registry,
        provider=resolved_provider,
        executor=executor,
        logger=logger,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info(
            "SQLMind starting",
            {
                "provider_mode": resolved_provider.mode,
                "sources": [s.id for s in resolved_settings.database_sources],
                "max_rows": resolved_settings.max_rows,
                "query_timeout_seconds": resolved_settings.query_timeout_seconds,
            },
        )
        try:
            yield
        finally:
            executor.shutdown()
            logger.info("SQLMind stopped")

    app = FastAPI(
        title="SQLMind",
        description=(
            "Controlled natural-language-to-SQL engine over authorized read-only SQLite sources."
        ),
        version="2.0.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.registry = registry
    app.state.executor = executor
    app.state.service = service
    app.state.logger = logger

    if resolved_settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(resolved_settings.cors_origins),
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type"],
        )

    @app.exception_handler(SQLMindError)
    async def handle_app_error(_request: Request, exc: SQLMindError) -> JSONResponse:
        body: dict[str, object] = {
            "error": {
                "code": exc.code,
                "message": exc.message,
            }
        }
        if exc.details:
            body["error"] = {"code": exc.code, "message": exc.message, **exc.details}
        return JSONResponse(status_code=exc.status_code, content=body)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = [
            ".".join(str(part) for part in err.get("loc", []))
            for err in exc.errors()[:10]
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "Request body failed validation",
                    "fields": fields,
                }
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled internal error", {"error_type": type(exc).__name__})
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An unexpected internal error occurred",
                }
            },
        )

    app.include_router(router)

    @app.get("/")
    async def root() -> dict[str, str]:
        return {
            "service": "SQLMind",
            "version": "2.0.0",
            "provider_mode": resolved_provider.mode,
        }

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> JSONResponse:
        try:
            default_db = registry.resolve(resolved_settings.default_source_id)
            return JSONResponse(
                status_code=200,
                content={
                    "status": "ready",
                    "default_source_id": default_db.id,
                    "provider_mode": resolved_provider.mode,
                },
            )
        except SQLMindError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "status": "not_ready",
                    "code": exc.code,
                },
            )

    return app


app = create_app()
