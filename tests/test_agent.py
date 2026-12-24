from dataclasses import replace

import pytest
from sqlmodel import select

from agent.planner import RulePlanner
from mcp_server.models import AuditEvent, ReplyDraft
from mcp_server.tools import TOOLS


@pytest.mark.parametrize(
    ("amount", "cents"), [("45 EUR", 4_500), ("1,200.50 EUR", 120_050), ("0.29 euros", 29)]
)
def test_amounts_become_exact_cents(amount, cents):
    plan = RulePlanner().plan(f"Refund {amount} on INV-2003 for CUS-1003")
    assert plan.steps[-1].arguments["amount_cents"] == cents


@pytest.mark.parametrize("amount", ["1.200 EUR", "-45 EUR", "10 EUR or 20 EUR", "45"])
def test_unclear_amounts_are_refused(amount):
    assert RulePlanner().plan(f"Refund {amount} on INV-2003 for CUS-1003").steps == []


def test_loop_records_plan_execution_and_verification(env):
    run = env.agent("Draft a reply to TCK-3002")
    rows = env.session.exec(
        select(AuditEvent).where(AuditEvent.run_id == run.run_id).order_by(AuditEvent.id)
    ).all()
    assert [row.event_type for row in rows] == [
        "plan",
        "tool_call",
        "verification",
        "tool_call",
        "verification",
    ]


def test_transient_failure_is_retried_without_duplicates(env, monkeypatch):
    original = TOOLS["draft_reply"]
    attempts = []

    def flaky(*args):
        attempts.append(1)
        data = original.handler(*args)
        if len(attempts) == 1:
            raise TimeoutError
        return data

    monkeypatch.setitem(TOOLS, "draft_reply", replace(original, handler=flaky))
    assert env.agent("Draft a reply to TCK-3002").status == "completed"
    assert (len(attempts), env.count(ReplyDraft)) == (2, 1)


def test_failed_verification_fails_the_run(env, monkeypatch):
    broken = replace(TOOLS["draft_reply"], verifier=lambda *_: False)
    monkeypatch.setitem(TOOLS, "draft_reply", broken)
    assert env.agent("Draft a reply to TCK-3002").status == "failed"
