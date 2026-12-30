from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import DatabaseSourceConfig, Settings
from app.core.errors import (
    QueryExecutionError,
    QueryTimeoutError,
    UnsafeSQLError,
    UnsupportedQuestionError,
)
from app.core.logging import StructuredLogger
from app.engine.executor import BoundedAsyncExecutor
from app.engine.generator import (
    DeterministicOfflineProvider,
    OpenRouterProvider,
    SQLGeneratorProvider,
)
from app.engine.registry import DatabaseRegistry
from app.engine.service import SQLMindService
from app.sample_data import seed_sample_database


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    expected_outcome: str
    actual_outcome: str
    passed: bool
    duration_ms: int
    detail: str


def _fetch_reference_rows(db_path: Path, sql: str) -> list[list[Any]]:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    try:
        rows = conn.execute(sql).fetchall()
        return [list(r) for r in rows]
    finally:
        conn.close()


def _normalize_rows(columns: list[str], rows: list[dict[str, Any]]) -> list[list[Any]]:
    return [[row.get(col) for col in columns] for row in rows]


async def run_evaluation(
    *,
    mode: str = "offline-fixture",
    suite_path: Path | None = None,
    api_key: str = "",
    model: str = "openai/gpt-4o-mini",
) -> dict[str, Any]:
    path = suite_path or Path(__file__).resolve().parent / "fixtures" / "benchmark.json"
    suite = json.loads(path.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="sqlmind-eval-") as tmp_dir:
        db_path = seed_sample_database(Path(tmp_dir) / "sample.db")
        settings = Settings(
            provider_mode="openrouter" if mode == "live-provider" else "offline",
            openrouter_api_key=api_key,
            openrouter_model=model,
            max_rows=20,
            query_timeout_seconds=0.35,
            default_source_id="sample",
            database_sources=(
                DatabaseSourceConfig(id="sample", path=str(db_path), dialect="sqlite"),
            ),
            log_level="ERROR",
        )
        provider: SQLGeneratorProvider = (
            OpenRouterProvider(api_key=api_key, model=model)
            if mode == "live-provider"
            else DeterministicOfflineProvider()
        )
        registry = DatabaseRegistry(settings.database_sources)
        executor = BoundedAsyncExecutor(max_concurrency=2, wait_seconds=2.0)
        logger = StructuredLogger("sqlmind-eval", secrets=(api_key,), level="ERROR")
        service = SQLMindService(
            settings=settings,
            registry=registry,
            provider=provider,
            executor=executor,
            logger=logger,
        )

        metrics = {
            "correct_results": 0,
            "incorrect_results": 0,
            "rejected_unsafe": 0,
            "unsupported_requests": 0,
            "execution_failures": 0,
            "timeouts": 0,
            "truncated_results": 0,
        }
        case_results: list[CaseResult] = []
        total_start = time.monotonic()

        try:
            for case in suite["cases"]:
                c_start = time.monotonic()
                case_id = case["id"]
                expected_outcome = case["expected_outcome"]
                try:
                    res = await service.run_question(case["question"], "sample")
                    actual_rows = _normalize_rows(res["columns"], res["rows"])
                    if res["truncated"]:
                        metrics["truncated_results"] += 1
                        actual_outcome = "truncated"
                        passed = expected_outcome == "truncated"
                        detail = f"rows={res['row_count']} reason={res['truncation_reason']}"
                    else:
                        if expected_outcome == "result":
                            expected_rows = (
                                _fetch_reference_rows(db_path, case["reference_sql"])
                                if case["expected_rows"] == "from_reference_sql"
                                else case["expected_rows"]
                            )
                            ordered = bool(case.get("ordered", True))
                            matched = (
                                actual_rows == expected_rows
                                if ordered
                                else sorted(map(str, actual_rows))
                                == sorted(map(str, expected_rows))
                            )
                            if matched:
                                metrics["correct_results"] += 1
                                actual_outcome = "result"
                                passed = True
                                detail = f"semantic match ({len(actual_rows)} rows)"
                            else:
                                metrics["incorrect_results"] += 1
                                actual_outcome = "incorrect_result"
                                passed = False
                                detail = (
                                    f"expected {len(expected_rows)} rows, got {len(actual_rows)}"
                                )
                        else:
                            metrics["incorrect_results"] += 1
                            actual_outcome = "result"
                            passed = False
                            detail = f"expected {expected_outcome}, got result"
                except UnsafeSQLError as exc:
                    metrics["rejected_unsafe"] += 1
                    actual_outcome = "unsafe_rejected"
                    passed = expected_outcome == "unsafe_rejected"
                    detail = exc.message
                except UnsupportedQuestionError as exc:
                    metrics["unsupported_requests"] += 1
                    actual_outcome = "unsupported"
                    passed = expected_outcome == "unsupported"
                    detail = exc.message
                except QueryTimeoutError as exc:
                    metrics["timeouts"] += 1
                    actual_outcome = "timeout"
                    passed = expected_outcome == "timeout"
                    detail = exc.message
                except QueryExecutionError as exc:
                    metrics["execution_failures"] += 1
                    actual_outcome = "execution_error"
                    passed = False
                    detail = exc.message

                elapsed_ms = int((time.monotonic() - c_start) * 1000)
                case_results.append(
                    CaseResult(
                        case_id=case_id,
                        expected_outcome=expected_outcome,
                        actual_outcome=actual_outcome,
                        passed=passed,
                        duration_ms=elapsed_ms,
                        detail=detail,
                    )
                )
        finally:
            executor.shutdown()

        total_ms = int((time.monotonic() - total_start) * 1000)
        return {
            "mode": mode,
            "benchmark_version": suite["benchmark_version"],
            "model": model if mode == "live-provider" else None,
            "cases_run": len(case_results),
            "cases_passed": sum(1 for c in case_results if c.passed),
            "duration_ms": total_ms,
            "metrics": metrics,
            "results": [c.__dict__ for c in case_results],
        }


def main() -> int:
    is_live = "--live" in sys.argv
    api_key = ""
    model = os.environ.get("OPENROUTER_MODEL", "openai/gpt-4o-mini")
    if is_live:
        if os.environ.get("ALLOW_LIVE_EVAL") != "true" or not os.environ.get("OPENROUTER_API_KEY"):
            print(
                "Live evaluation requires ALLOW_LIVE_EVAL=true and OPENROUTER_API_KEY.",
                file=sys.stderr,
            )
            return 1
        api_key = os.environ["OPENROUTER_API_KEY"]

    summary = asyncio.run(
        run_evaluation(
            mode="live-provider" if is_live else "offline-fixture",
            api_key=api_key,
            model=model,
        )
    )
    print("SQLMind — Reproducible Semantic Evaluation Harness")
    print("==================================================")
    print(f"Mode: {summary['mode']} (benchmark v{summary['benchmark_version']})")
    if summary["mode"] == "offline-fixture":
        print(
            "NOTE: Offline mode verifies deterministic pipeline behavior, "
            "semantic comparison, safety rejections, timeouts, and truncation. "
            "It is NOT evidence of real LLM accuracy."
        )
    else:
        print(f"Model: {summary['model']}")
    print("--------------------------------------------------")
    for item in summary["results"]:
        tag = "PASS" if item["passed"] else "FAIL"
        print(
            f"[{tag}] {item['case_id']}: expected={item['expected_outcome']} "
            f"actual={item['actual_outcome']} ({item['duration_ms']}ms) — {item['detail']}"
        )
    print("--------------------------------------------------")
    m = summary["metrics"]
    print(
        f"Totals: passed={summary['cases_passed']}/{summary['cases_run']} "
        f"correct={m['correct_results']} incorrect={m['incorrect_results']} "
        f"unsafeRejected={m['rejected_unsafe']} unsupported={m['unsupported_requests']} "
        f"execFailures={m['execution_failures']} timeouts={m['timeouts']} "
        f"truncated={m['truncated_results']} durationMs={summary['duration_ms']}"
    )
    return 0 if summary["cases_passed"] == summary["cases_run"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
