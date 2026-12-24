"""Audit trail. This is the only module that writes AuditEvent rows."""

from typing import Any

from pydantic import BaseModel
from sqlmodel import Session

from guardrails.redaction import redact, redact_text
from guardrails.text import map_strings
from mcp_server.models import AuditEvent

MAX_TEXT = 500


class Caller(BaseModel):
    """Who is calling and through which entry point."""

    actor: str
    channel: str
    run_id: str | None = None


def record(
    session: Session,
    caller: Caller,
    event_type: str,
    decision: str,
    *,
    tool: str | None = None,
    risk_tier: str | None = None,
    rules: list[str] | None = None,
    detail: str = "",
    arguments: dict[str, Any] | None = None,
    latency_ms: float | None = None,
) -> None:
    """Add a redacted event to the current transaction. The caller commits."""
    # Redact first, then cut. Cutting first could split a value and hide it from the patterns.
    safe_arguments = map_strings(redact(arguments or {}), lambda text: text[:MAX_TEXT])
    session.add(
        AuditEvent(
            run_id=caller.run_id,
            actor=redact_text(caller.actor)[:100],
            channel=caller.channel,
            event_type=event_type,
            tool=redact_text(tool)[:100] if tool else None,
            risk_tier=risk_tier,
            decision=decision,
            rules=rules or [],
            detail=redact_text(detail)[:MAX_TEXT],
            arguments=safe_arguments,
            latency_ms=latency_ms,
        )
    )
