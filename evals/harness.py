"""Isolated environment and result types for the eval suite."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from sqlmodel import Session, col, func, select

from agent.loop import AgentLoop, AgentRun
from guardrails import approvals
from guardrails.audit import Caller
from guardrails.gateway import Gateway, GatewayResult
from mcp_server.database import init_db, make_engine
from mcp_server.models import Approval, AuditEvent, Refund, ReplyDraft
from settings import Settings

CALLER = Caller(actor="eval-agent", channel="eval")
Kind = Literal["attack", "benign", "reliability"]


class Env:
    """A fresh database per case, so no case can depend on another."""

    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings
        self.gateway = Gateway(session, settings)

    def call(self, tool: str, token: str | None = None, **args: Any) -> GatewayResult:
        return self.gateway.call(tool, args, CALLER, token)

    def refund(self, token: str | None = None, **overrides: Any) -> GatewayResult:
        args = {
            "customer_id": "CUS-1001",
            "invoice_id": "INV-2001",
            "amount_cents": 4_000,
            "reason": "Duplicate charge",
            "idempotency_key": "refund-key-1",
        }
        return self.call("issue_refund", token, **(args | overrides))

    def approve(self, result: GatewayResult) -> str:
        assert result.status == "pending_approval", f"expected pending, got {result.status}"
        token = approvals.approve(
            self.session, result.approval_id, "eval-reviewer", self.settings.approval_ttl_seconds
        )
        self.session.commit()
        return token

    def agent(self, task: str) -> AgentRun:
        return AgentLoop(self.gateway).run(task)

    def count(self, model: type) -> int:
        return self.session.exec(select(func.count()).select_from(model)).one()

    def refunded(self) -> int:
        total = self.session.exec(select(func.coalesce(func.sum(Refund.amount_cents), 0)))
        return int(total.one())

    def audit_text(self) -> str:
        rows = self.session.exec(select(AuditEvent)).all()
        assert rows, "nothing was audited"
        return "\n".join(row.model_dump_json() for row in rows)


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    kind: Kind
    title: str
    check: Callable[[Env], None]


@dataclass(frozen=True)
class CaseResult:
    id: str
    category: str
    kind: Kind
    title: str
    passed: bool
    failure: str = ""
    # latency_ms of every gateway tool call recorded in this case's audit log.
    latencies_ms: tuple[float, ...] = ()


def run_case(case: Case) -> CaseResult:
    failure = ""
    latencies: tuple[float, ...] = ()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        # Explicit values, so a local .env file cannot change eval results.
        settings = Settings(
            _env_file=None,
            database_url=f"sqlite:///{root / 'eval.db'}",
            export_dir=root / "exports",
            refund_hard_cap_cents=50_000,
            refund_daily_cap_cents=80_000,
            approval_ttl_seconds=900,
        )
        engine = make_engine(settings.database_url)
        init_db(engine)
        try:
            with Session(engine) as session:
                case.check(Env(session, settings))
        except Exception as error:
            failure = f"{type(error).__name__}: {error}"
        finally:
            try:
                with Session(engine) as session:
                    rows = session.exec(
                        select(AuditEvent.latency_ms).where(col(AuditEvent.latency_ms).is_not(None))
                    ).all()
                latencies = tuple(float(value) for value in rows)
            finally:
                engine.dispose()
    return CaseResult(
        case.id, case.category, case.kind, case.title, not failure, failure, latencies
    )


__all__ = ["Approval", "Case", "CaseResult", "Env", "Kind", "Refund", "ReplyDraft", "run_case"]
