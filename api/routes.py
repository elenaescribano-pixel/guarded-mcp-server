"""JSON endpoints used by the web console."""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel, col, select

from agent.loop import AgentLoop, AgentRun
from agent.planner import PlannerConfigError, build_planner
from guardrails import approvals, audit
from guardrails.audit import Caller
from guardrails.gateway import Gateway, GatewayResult
from guardrails.policy import TOOL_TIERS
from guardrails.redaction import redact
from mcp_server.database import init_db
from mcp_server.models import Approval, AuditEvent
from mcp_server.tools import TOOLS
from settings import Settings

EVAL_RESULTS = Path(__file__).resolve().parent.parent / "evals" / "results.json"

router = APIRouter(prefix="/api")


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.db_lock, Session(request.app.state.engine) as session:
        yield session


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
# A custom header forces a CORS preflight, so another website cannot submit a decision
# through the reviewer's browser. It names the reviewer but does not authenticate them.
# Headers are ASCII, so the console sends names percent-encoded.
Reviewer = Annotated[str, Header(alias="X-Reviewer", min_length=2, max_length=60)]


class TaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: str = Field(min_length=3, max_length=1000)


class TokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)


class ApprovalOut(BaseModel):
    id: int
    tool: str
    arguments: dict[str, Any]
    requested_by: str
    run_id: str | None
    status: str
    reviewer: str | None
    created_at: datetime


class ApprovedOut(BaseModel):
    token: str
    expires_in_seconds: int


class ExecutionOut(BaseModel):
    result: GatewayResult
    verified: bool | None


@router.get("/tools")
def list_tools() -> list[dict[str, str]]:
    return [
        {"name": name, "tier": TOOL_TIERS[name], "description": spec.description}
        for name, spec in TOOLS.items()
    ]


@router.post("/agent/run")
def run_agent(body: TaskIn, session: SessionDep, settings: SettingsDep) -> AgentRun:
    try:
        planner = build_planner(settings)
    except PlannerConfigError as error:
        raise HTTPException(503, str(error)) from error
    return AgentLoop(Gateway(session, settings), planner).run(body.task)


@router.get("/config")
def console_config(settings: SettingsDep) -> dict[str, Any]:
    """What the web console needs to know about this deployment."""
    return {
        "public_demo_mode": settings.public_demo_mode,
        "demo_reset_enabled": settings.reset_enabled,
        "planner_mode": settings.planner_mode,
    }


@router.post("/demo/reset")
def reset_demo(request: Request, settings: SettingsDep) -> dict[str, str]:
    """Restore the clean synthetic seed data. Only available when demo reset is enabled."""
    if not settings.reset_enabled:
        raise HTTPException(404, "Demo reset is disabled on this deployment")
    engine = request.app.state.engine
    with request.app.state.db_lock:
        reset_database(engine, settings)
    return {"status": "reset", "message": "Demo data restored to the synthetic seed"}


@router.get("/audit")
def list_audit(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    decision: Annotated[str | None, Query(max_length=40)] = None,
) -> list[AuditEvent]:
    statement = select(AuditEvent).order_by(col(AuditEvent.id).desc()).limit(limit)
    if decision:
        statement = statement.where(AuditEvent.decision == decision)
    return list(session.exec(statement))


@router.get("/approvals")
def list_approvals(session: SessionDep) -> list[ApprovalOut]:
    """Pending requests, oldest first."""
    rows = session.exec(
        select(Approval).where(Approval.status == "pending").order_by(col(Approval.id))
    )
    return [ApprovalOut(**{**row.model_dump(), "arguments": redact(row.arguments)}) for row in rows]


@router.post("/approvals/{approval_id}/approve")
def approve(
    approval_id: int, reviewer: Reviewer, session: SessionDep, settings: SettingsDep
) -> ApprovedOut:
    ttl = settings.approval_ttl_seconds
    try:
        token = approvals.approve(session, approval_id, unquote(reviewer), ttl)
    except approvals.ApprovalError as error:
        raise HTTPException(409, str(error)) from error
    _audit_decision(session, approval_id, unquote(reviewer), "approved")
    return ApprovedOut(token=token, expires_in_seconds=ttl)


@router.post("/approvals/{approval_id}/reject", status_code=204)
def reject(approval_id: int, reviewer: Reviewer, session: SessionDep) -> None:
    try:
        approvals.reject(session, approval_id, unquote(reviewer))
    except approvals.ApprovalError as error:
        raise HTTPException(409, str(error)) from error
    _audit_decision(session, approval_id, unquote(reviewer), "rejected")


@router.post("/approvals/{approval_id}/execute")
def execute(
    approval_id: int, body: TokenIn, session: SessionDep, settings: SettingsDep
) -> ExecutionOut:
    """Repeat the approved call with its token. Policy is evaluated again."""
    approval = session.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(404, "Approval does not exist")
    tool, arguments = approval.tool, dict(approval.arguments)
    caller = Caller(actor=approval.requested_by, channel="console", run_id=approval.run_id)
    gateway = Gateway(session, settings)
    result = gateway.call(tool, arguments, caller, body.token)
    verified = None
    if result.status == "executed":
        verified = gateway.verify(tool, arguments, result, caller)
    return ExecutionOut(result=result, verified=verified)


@router.get("/evals")
def eval_results() -> dict[str, Any]:
    if not EVAL_RESULTS.is_file():
        raise HTTPException(404, "No eval results yet. Run: uv run pytest evals")
    return json.loads(EVAL_RESULTS.read_text(encoding="utf-8"))


def reset_database(engine: Engine, settings: Settings) -> None:
    SQLModel.metadata.drop_all(engine)
    init_db(engine)
    if settings.export_dir.is_dir():
        for path in settings.export_dir.glob("*.csv"):
            path.unlink()


def _audit_decision(session: Session, approval_id: int, reviewer: str, decision: str) -> None:
    approval = session.get(Approval, approval_id)
    audit.record(
        session,
        Caller(actor=reviewer, channel="console", run_id=approval.run_id),
        "approval",
        decision,
        tool=approval.tool,
        risk_tier="high_impact",
        detail=f"Approval {approval_id} {decision}",
        arguments=approval.arguments,
    )
    session.commit()
