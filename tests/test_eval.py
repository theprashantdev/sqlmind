import pytest

from eval.runner import run_evaluation


@pytest.mark.asyncio
async def test_offline_semantic_evaluation_harness():
    summary = await run_evaluation(mode="offline-fixture")
    assert summary["mode"] == "offline-fixture"
    assert summary["cases_run"] == 10
    assert summary["cases_passed"] == 10
    metrics = summary["metrics"]
    assert metrics["correct_results"] == 5
    assert metrics["incorrect_results"] == 0
    assert metrics["rejected_unsafe"] == 2
    assert metrics["unsupported_requests"] == 1
    assert metrics["execution_failures"] == 0
    assert metrics["timeouts"] == 1
    assert metrics["truncated_results"] == 1
