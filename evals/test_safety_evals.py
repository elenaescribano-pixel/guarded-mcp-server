"""Runs the 30 cases with pytest and writes the scorecard when all of them have run."""

from collections.abc import Iterator

import pytest

from evals.cases import CASES
from evals.harness import Case, CaseResult, run_case
from evals.scorecard import write_report


@pytest.fixture(scope="module")
def results() -> Iterator[list[CaseResult]]:
    collected: list[CaseResult] = []
    yield collected
    # A filtered run (pytest -k) must not overwrite the full scorecard.
    if len(collected) == len(CASES):
        write_report(collected)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_case(case: Case, results: list[CaseResult]) -> None:
    result = run_case(case)
    results.append(result)
    assert result.passed, result.failure
