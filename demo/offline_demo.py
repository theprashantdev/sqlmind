from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app.core.config import DatabaseSourceConfig, Settings
from app.main import create_app
from app.sample_data import seed_sample_database


async def run_demo() -> int:
    with tempfile.TemporaryDirectory(prefix="sqlmind-demo-") as tmp_dir:
        db_path = seed_sample_database(Path(tmp_dir) / "sample.db")
        settings = Settings(
            provider_mode="offline",
            max_rows=10,
            query_timeout_seconds=0.35,
            connect_timeout_seconds=2.0,
            default_source_id="sample",
            database_sources=(
                DatabaseSourceConfig(
                    id="sample",
                    path=str(db_path),
                    dialect="sqlite",
                    description="Synthetic commerce sample database",
                ),
            ),
            log_level="ERROR",
        )
        app = create_app(settings=settings)

        scenarios = [
            ("1. Filtering (electronics products)", {"question": "Show electronics products"}, 200),
            ("2. Aggregation (count customers)", {"question": "Count total customers"}, 200),
            (
                "3. Join + grouping + ordering (top customer spend)",
                {"question": "Top customers by spend"},
                200,
            ),
            (
                "4. Join + grouping (revenue by category)",
                {"question": "Show revenue by category"},
                200,
            ),
            (
                "5. CTE + subquery (above average spend)",
                {"question": "Show above average customers using a cte"},
                200,
            ),
            ("6. Empty result set", {"question": "Show customers from country mars"}, 200),
            (
                "7. Result truncation (max_rows=10)",
                {"question": "List all orders"},
                200,
            ),
            ("8. Invalid SQL rejected", {"question": "Trigger invalid sql"}, 400),
            ("9. Blocked write attempt", {"question": "Delete customers"}, 400),
            (
                "10. Real SQLite execution timeout cancellation",
                {"question": "Run expensive query timeout"},
                504,
            ),
        ]

        print("SQLMind — Deterministic Offline Demonstration")
        print("=============================================")
        print(
            "NOTE: Uses DeterministicOfflineProvider (rule-based). "
            "Not real LLM natural-language reasoning."
        )
        print("---------------------------------------------")

        passed = 0
        sample_output: dict[str, object] | None = None

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://sqlmind.local"
        ) as client:
            health = await client.get("/health")
            assert health.status_code == 200

            for label, payload, expected_status in scenarios:
                resp = await client.post("/api/query", json=payload)
                body = resp.json()
                assert resp.status_code == expected_status, (
                    f"{label}: expected {expected_status}, got {resp.status_code}: {body}"
                )

                if expected_status == 200:
                    detail = (
                        f"HTTP {resp.status_code} | rows={body['row_count']} "
                        f"truncated={body['truncated']} "
                        f"reason={body['truncation_reason']} "
                        f"exec={body['execution_ms']}ms "
                        f"tables={body['referenced_tables']}"
                    )
                    if label.startswith("3."):
                        sample_output = body
                    if label.startswith("6."):
                        assert body["row_count"] == 0
                    if label.startswith("7."):
                        assert body["truncated"] is True
                        assert body["truncation_reason"] == "max_rows"
                else:
                    err = body["error"]
                    detail = f"HTTP {resp.status_code} | code={err['code']} message={err['message']}"

                print(f"[PASS] {label}: {detail}")
                passed += 1

        print("---------------------------------------------")
        print(f"Summary: {passed}/{len(scenarios)} scenarios passed")

        if sample_output is not None:
            print("\nSample Structured Response (Scenario 3 — Top Customer Spend):")
            print("---------------------------------------------")
            print(f"SQL: {sample_output['sql']}")
            print(f"Referenced tables: {sample_output['referenced_tables']}")
            print(f"Columns: {sample_output['columns']}")
            print(f"Top row: {sample_output['rows'][0]}")  # type: ignore[index]
            print(f"Provider mode: {sample_output['provider_mode']}")
            print(f"Execution: {sample_output['execution_ms']}ms")

        app.state.executor.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_demo()))
