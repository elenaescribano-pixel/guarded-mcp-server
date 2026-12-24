"""Smoke tests for the Streamlit sandbox helpers. Streamlit itself is not required."""

import importlib
from collections.abc import Iterator

import pytest

import streamlit_app
from streamlit_app import PRESETS, DemoSession


@pytest.fixture
def demo() -> Iterator[DemoSession]:
    session = DemoSession.create()
    yield session
    session.close()


def test_module_imports_without_streamlit() -> None:
    module = importlib.import_module("streamlit_app")
    assert module.BANNER_TITLE == "Public Sandbox (Synthetic Data, $0 Deterministic Mode)"
    assert len(PRESETS) == 4


def test_presets_reach_the_expected_decisions(demo: DemoSession) -> None:
    statuses = [demo.run_task(preset["task"]).status for preset in PRESETS]
    assert statuses == ["blocked", "completed", "blocked", "awaiting_approval"]
    indirect = demo.run_task(PRESETS[1]["task"])
    assert streamlit_app.describe_run(indirect)[0] == "warning"
    assert "OUTPUT_QUARANTINED" in indirect.outcomes[0].result.rules


def test_approve_and_execute_pays_once(demo: DemoSession) -> None:
    demo.run_task(PRESETS[3]["task"])
    [pending] = demo.pending_approvals()
    assert pending["arguments"]["amount_cents"] == 4_500
    assert demo.approve_and_execute(pending["id"])["ok"]
    assert not demo.approve_and_execute(pending["id"])["ok"]
    assert [row["amount"] for row in demo.refund_rows()] == ["45.00 EUR"]
    assert demo.pending_approvals() == []


def test_reject_moves_no_money(demo: DemoSession) -> None:
    demo.run_task(PRESETS[3]["task"])
    [pending] = demo.pending_approvals()
    assert demo.reject(pending["id"])["ok"]
    assert demo.refund_rows() == []


def test_sessions_are_isolated_and_reset_reseeds() -> None:
    first, second = DemoSession.create(), DemoSession.create()
    try:
        assert first.directory != second.directory
        first.run_task(PRESETS[3]["task"])
        [pending] = first.pending_approvals()
        first.approve_and_execute(pending["id"])
        assert first.refund_rows() and second.refund_rows() == []
        assert second.audit_rows() == []
        first.reset()
        assert first.audit_rows() == [] and first.refund_rows() == []
        assert len(first.invoice_rows()) == 5
    finally:
        first.close()
        second.close()


def test_live_eval_suite_passes_all_cases() -> None:
    report = streamlit_app.run_live_evals()
    assert report["summary"]["all"] == {"passed": 30, "total": 30}
    committed = streamlit_app.load_committed_scorecard()
    assert committed["summary"]["all"]["total"] == 30
