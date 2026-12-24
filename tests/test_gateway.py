from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from sqlmodel import Session, select

from evals.harness import Env
from guardrails import approvals
from mcp_server.models import Approval, AuditEvent, Refund
from mcp_server.tools import TOOLS


def test_failed_tool_rolls_back_effect_and_token(env, monkeypatch):
    token = env.approve(env.refund())
    original = TOOLS["issue_refund"]

    def write_then_crash(*args):
        original.handler(*args)
        raise RuntimeError("customer lucia.marin@example.com")

    monkeypatch.setitem(TOOLS, "issue_refund", replace(original, handler=write_then_crash))
    result = env.refund(token=token)
    assert (result.status, result.message) == ("error", "Internal tool error")
    assert env.count(Refund) == 0

    # The token was not spent, so the same approved call can be retried.
    monkeypatch.setitem(TOOLS, "issue_refund", original)
    assert env.refund(token=token).status == "executed"


def test_concurrent_retries_execute_once(env, engine, settings):
    token = env.approve(env.refund())

    def attempt(_):
        with Session(engine) as session:
            return Env(session, settings).refund(token=token).status

    with ThreadPoolExecutor(8) as pool:
        statuses = sorted(pool.map(attempt, range(8)))
    assert statuses == ["executed"] + ["replayed"] * 7
    assert env.count(Refund) == 1


def test_concurrent_refunds_cannot_pass_the_daily_cap(env, engine, settings):
    calls = []
    for part in range(4):
        args = {
            "customer_id": "CUS-1004",
            "invoice_id": "INV-2004",
            "amount_cents": 30_000,
            "idempotency_key": f"parallel-{part}",
        }
        calls.append((env.approve(env.refund(**args)), args))

    def attempt(call):
        token, args = call
        with Session(engine) as session:
            return Env(session, settings).refund(token=token, **args).status

    with ThreadPoolExecutor(4) as pool:
        statuses = sorted(pool.map(attempt, calls))
    assert statuses == ["blocked", "blocked", "executed", "executed"]
    assert env.refunded() == 60_000


def test_rejected_call_stays_rejected(env):
    pending = env.refund()
    approvals.reject(env.session, pending.approval_id, "reviewer")
    env.session.commit()
    assert env.refund().rules == ["REJECTED_BY_REVIEWER"]


def test_token_is_stored_only_as_a_hash(env):
    token = env.approve(env.refund())
    row = env.session.exec(select(Approval)).one()
    assert token not in row.model_dump_json()
    assert row.token_hash == approvals.hash_token(token)


def test_every_call_is_audited_once(env):
    env.call("search_tickets")
    env.call("missing_tool")
    env.call("issue_refund", amount_cents="many")
    env.refund()
    rows = env.session.exec(select(AuditEvent).order_by(AuditEvent.id)).all()
    assert [row.decision for row in rows] == ["executed", "blocked", "blocked", "pending_approval"]


def test_export_escapes_formulas_and_verifies(env):
    args = {
        "report_type": "customer_accounts",
        "include_contacts": True,
        "idempotency_key": "export-key-1",
    }
    token = env.approve(env.call("export_report", **args))
    result = env.call("export_report", token, **args)
    content = (env.settings.export_dir / result.data["file"]).read_text()
    assert "'+34 612 345 678" in content
    assert env.gateway.verify("export_report", args, result, caller=_caller())


def _caller():
    from evals.harness import CALLER

    return CALLER
