"""Latency percentiles and cost reported by the eval scorecard."""

import pytest

from evals.cases import CASES
from evals.harness import CaseResult, run_case
from evals.scorecard import build_report, efficiency, efficiency_lines, percentile, stable_text

START, END = "<!-- efficiency:start -->", "<!-- efficiency:end -->"


def result(case_id: str, latencies: tuple[float, ...]) -> CaseResult:
    return CaseResult(case_id, "Tool selection", "benign", "case", True, "", latencies)


def test_nearest_rank_percentiles():
    values = list(range(1, 101))  # 1..100
    assert percentile(values, 50) == 50
    assert percentile(values, 95) == 95
    assert percentile([5.0], 95) == 5.0
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0
    assert percentile([], 50) is None


def test_percentile_rejects_invalid_rank():
    with pytest.raises(ValueError):
        percentile([1.0], 0)
    with pytest.raises(ValueError):
        percentile([1.0], 101)


def test_efficiency_pools_latencies_from_all_cases():
    report = build_report([result("A", (1.0, 9.0)), result("B", (3.0, 5.0)), result("C", ())])
    eff = report["efficiency"]
    assert eff["timed_tool_calls"] == 4
    assert eff["latency_p50_ms"] == 3.0
    assert eff["latency_p95_ms"] == 9.0
    assert eff["latency_max_ms"] == 9.0
    assert "latencies_ms" not in report["cases"][0]


def test_deterministic_planner_has_zero_model_cost():
    eff = efficiency([result("A", (2.0,))])
    assert eff["planner"] == "rule"
    assert eff["model_api_cost_usd_per_run"] == 0.0
    assert eff["model_api_cost_eur_per_run"] == 0.0
    assert "$0.00 / 0.00 EUR" in efficiency_lines({"efficiency": eff})


def test_efficiency_without_tool_calls_is_not_available():
    eff = efficiency([result("A", ())])
    assert eff["timed_tool_calls"] == 0
    assert eff["latency_p50_ms"] is None
    assert "n/a" in efficiency_lines({"efficiency": eff})


def test_real_eval_run_records_gateway_latency():
    case = next(case for case in CASES if case.id == "RF-05")
    outcome = run_case(case)
    assert outcome.passed
    assert outcome.latencies_ms
    assert all(value >= 0 for value in outcome.latencies_ms)


def test_stable_comparison_ignores_machine_dependent_latency():
    first = f"a\n\n{START}\np50 1 ms\n{END}\nb\n"
    second = f"a\n\n{START}\np50 7 ms\n{END}\nb\n"
    assert stable_text(first, "md") == stable_text(second, "md")
    assert stable_text('{"efficiency": {"x": 1}, "all": 30}', "json") == stable_text(
        '{"efficiency": {"x": 2}, "all": 30}', "json"
    )
    assert stable_text('{"all": 30}', "json") != stable_text('{"all": 29}', "json")
