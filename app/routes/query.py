from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import SQLMindError
from app.engine.service import SQLMindService

router = APIRouter(prefix="/api", tags=["query"])


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=1_000)
    source_id: str | None = Field(default=None, min_length=1, max_length=64)
    max_rows: int | None = Field(default=None, ge=1, le=5_000)
    query_timeout_seconds: float | None = Field(default=None, gt=0.0, le=30.0)


class SchemaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_id: str | None = Field(default=None, min_length=1, max_length=64)


def _get_service(request: Request) -> SQLMindService:
    service = getattr(request.app.state, "service", None)
    if service is None:
        raise SQLMindError("Service not initialized", status_code=503)
    return service


@router.get("/databases")
async def list_databases(request: Request) -> dict[str, object]:
    service = _get_service(request)
    return {"databases": service.list_databases()}


@router.post("/schema")
async def get_schema(req: SchemaRequest, request: Request) -> dict[str, object]:
    service = _get_service(request)
    default_id: str = request.app.state.settings.default_source_id
    source_id = req.source_id or default_id
    return await service.get_schema(source_id)


@router.post("/query")
async def natural_language_query(req: QueryRequest, request: Request) -> dict[str, object]:
    service = _get_service(request)
    default_id: str = request.app.state.settings.default_source_id
    source_id = req.source_id or default_id
    return await service.run_question(
        req.question,
        source_id,
        max_rows_override=req.max_rows,
        query_timeout_override=req.query_timeout_seconds,
    )
