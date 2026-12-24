"""Human approval with single-use tokens.

A token is valid for one tool, one exact set of arguments and a short time. The database
keeps only its hash, so reading the approvals table does not reveal a usable token.
"""

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from sqlmodel import Session, col, select, update

from mcp_server.models import Approval, utcnow


class ApprovalError(Exception):
    """The approval is missing or is no longer in the required state."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def effective_status(approval: Approval) -> str:
    if approval.status == "approved" and approval.expires_at <= utcnow():
        return "expired"
    return approval.status


def request_approval(
    session: Session,
    tool: str,
    args_hash: str,
    arguments: dict[str, Any],
    requested_by: str,
    run_id: str | None,
) -> Approval:
    """Return the open request for this exact call, or create one."""
    latest = session.exec(
        select(Approval)
        .where(Approval.tool == tool, Approval.args_hash == args_hash)
        .order_by(col(Approval.id).desc())
    ).first()
    if latest and effective_status(latest) in {"pending", "approved", "rejected"}:
        return latest
    approval = Approval(
        tool=tool,
        args_hash=args_hash,
        arguments=arguments,
        requested_by=requested_by,
        run_id=run_id,
    )
    session.add(approval)
    session.flush()
    return approval


def approve(session: Session, approval_id: int, reviewer: str, ttl_seconds: int) -> str:
    """Approve a pending request and return the token. It cannot be read again later."""
    token = secrets.token_urlsafe(32)
    _decide(
        session,
        approval_id,
        status="approved",
        reviewer=reviewer,
        token_hash=hash_token(token),
        expires_at=utcnow() + timedelta(seconds=ttl_seconds),
    )
    return token


def reject(session: Session, approval_id: int, reviewer: str) -> None:
    _decide(session, approval_id, status="rejected", reviewer=reviewer)


def _decide(session: Session, approval_id: int, **values: Any) -> None:
    # The status check is inside the UPDATE, so two reviewers cannot both decide.
    changed = session.exec(
        update(Approval)
        .where(col(Approval.id) == approval_id, col(Approval.status) == "pending")
        .values(decided_at=utcnow(), **values)
    )
    if changed.rowcount != 1:
        raise ApprovalError("Approval does not exist or was already decided")


def consume_token(session: Session, token: str, tool: str, args_hash: str) -> bool:
    """Spend the token if it matches this exact call. Returns False otherwise."""
    changed = session.exec(
        update(Approval)
        .where(
            col(Approval.token_hash) == hash_token(token),
            col(Approval.tool) == tool,
            col(Approval.args_hash) == args_hash,
            col(Approval.status) == "approved",
            col(Approval.expires_at) > utcnow(),
        )
        .values(status="consumed")
    )
    return changed.rowcount == 1
