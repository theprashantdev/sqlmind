from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import DatabaseSourceConfig, Settings
from app.main import create_app
from app.sample_data import seed_sample_database


@pytest.fixture
def sample_db_path(tmp_path: Path) -> Path:
    return seed_sample_database(tmp_path / "sample.db")


@pytest.fixture
def test_settings(sample_db_path: Path) -> Settings:
    return Settings(
        provider_mode="offline",
        openrouter_api_key="synthetic-test-secret-value",
        max_rows=10,
        max_response_bytes=262_144,
        query_timeout_seconds=0.35,
        connect_timeout_seconds=2.0,
        max_concurrency=4,
        default_source_id="sample",
        database_sources=(
            DatabaseSourceConfig(
                id="sample",
                path=str(sample_db_path),
                dialect="sqlite",
                description="Synthetic test SQLite database",
            ),
        ),
        log_level="ERROR",
    )


@pytest.fixture
async def client(test_settings: Settings):
    app = create_app(settings=test_settings)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as async_client:
        yield async_client
    app.state.executor.shutdown()
