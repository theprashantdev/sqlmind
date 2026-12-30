import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app


@pytest.mark.asyncio
async def test_health_ready_root_and_openapi(client):
    assert (await client.get("/health")).json() == {"status": "ok"}
    assert (await client.get("/ready")).status_code == 200
    assert (await client.get("/")).json()["service"] == "SQLMind"
    assert (await client.get("/openapi.json")).status_code == 200
    assert (await client.get("/docs")).status_code == 200


@pytest.mark.asyncio
async def test_real_sqlite_query_lifecycle_no_mocks(client):
    dbs = await client.get("/api/databases")
    assert dbs.status_code == 200
    assert dbs.json()["databases"][0]["id"] == "sample"

    schema = await client.post("/api/schema", json={"source_id": "sample"})
    assert schema.status_code == 200
    assert schema.json()["table_count"] == 4

    resp = await client.post(
        "/api/query",
        json={"question": "Top customers by spend", "source_id": "sample"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["provider_mode"] == "deterministic_offline"
    assert data["validation"]["is_safe"] is True
    assert set(data["referenced_tables"]) == {"customers", "orders"}
    assert data["row_count"] == 5
    assert isinstance(data["execution_ms"], int)
    assert data["truncated"] is False


@pytest.mark.asyncio
async def test_unauthorized_source_and_caller_url_rejected(client):
    bad_source = await client.post(
        "/api/query",
        json={"question": "Count customers", "source_id": "not-authorized"},
    )
    assert bad_source.status_code == 403
    assert bad_source.json()["error"]["code"] == "UNAUTHORIZED_DATABASE"

    # Legacy caller-supplied database_url MUST be rejected by strict schema.
    raw_url = await client.post(
        "/api/query",
        json={"question": "Count customers", "database_url": "sqlite:////etc/passwd"},
    )
    assert raw_url.status_code == 422
    assert raw_url.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.asyncio
async def test_unsafe_invalid_unsupported_and_truncated_queries(client):
    unsafe = await client.post("/api/query", json={"question": "Delete customers"})
    assert unsafe.status_code == 400
    assert unsafe.json()["error"]["code"] == "UNSAFE_SQL"

    invalid = await client.post("/api/query", json={"question": "Trigger invalid sql"})
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "UNSAFE_SQL"

    unsupported = await client.post("/api/query", json={"question": "Forecast rain tomorrow"})
    assert unsupported.status_code == 422
    assert unsupported.json()["error"]["code"] == "UNSUPPORTED_QUESTION"

    truncated = await client.post("/api/query", json={"question": "List all orders"})
    assert truncated.status_code == 200
    assert truncated.json()["row_count"] == 10
    assert truncated.json()["truncated"] is True
    assert truncated.json()["truncation_reason"] == "max_rows"


@pytest.mark.asyncio
async def test_timeout_cancels_query_while_health_stays_responsive(client):
    async def slow_query():
        return await client.post("/api/query", json={"question": "Run expensive query timeout"})

    async def ping_health():
        await asyncio.sleep(0.05)
        return await client.get("/health")

    slow_resp, health_resp = await asyncio.gather(slow_query(), ping_health())
    assert health_resp.status_code == 200
    assert slow_resp.status_code == 504
    assert slow_resp.json()["error"]["code"] == "QUERY_TIMEOUT"


@pytest.mark.asyncio
async def test_internal_error_redacted_and_no_secret_leak(test_settings: Settings):
    secret = "sk-or-v1-never-expose-this-token"
    app = create_app(
        settings=Settings(
            **{
                **test_settings.__dict__,
                "openrouter_api_key": secret,
            }
        )
    )

    @app.get("/boom")
    async def boom():
        raise RuntimeError(f"leaked secret {secret} /var/private/db.sqlite")

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    ) as ac:
        resp = await ac.get("/boom")
    app.state.executor.shutdown()

    assert resp.status_code == 500
    text = resp.text
    assert secret not in text
    assert "/var/private/db.sqlite" not in text
    assert resp.json()["error"]["code"] == "INTERNAL_ERROR"
