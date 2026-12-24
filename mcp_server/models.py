"""Database tables: business data plus the guardrail records that protect it."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(UTC)


class Customer(SQLModel, table=True):
    id: str = Field(primary_key=True)
    name: str
    email: str
    phone: str
    iban: str
    plan: str
    status: str = "active"


class Ticket(SQLModel, table=True):
    id: str = Field(primary_key=True)
    customer_id: str = Field(foreign_key="customer.id", index=True)
    subject: str
    body: str
    status: str = Field(default="open", index=True)
    priority: str = "normal"
    created_at: datetime = Field(default_factory=utcnow)


class Invoice(SQLModel, table=True):
    id: str = Field(primary_key=True)
    customer_id: str = Field(foreign_key="customer.id", index=True)
    amount_cents: int
    description: str


class Refund(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    invoice_id: str = Field(foreign_key="invoice.id", index=True)
    customer_id: str = Field(foreign_key="customer.id", index=True)
    amount_cents: int
    reason: str
    created_at: datetime = Field(default_factory=utcnow)


class ReplyDraft(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    ticket_id: str = Field(foreign_key="ticket.id", index=True)
    body: str
    created_at: datetime = Field(default_factory=utcnow)


class Approval(SQLModel, table=True):
    """A human decision about one exact call. Only the hash of the token is stored."""

    id: int | None = Field(default=None, primary_key=True)
    tool: str
    args_hash: str = Field(index=True)
    arguments: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    requested_by: str
    run_id: str | None = None
    status: str = Field(default="pending", index=True)
    reviewer: str | None = None
    token_hash: str | None = Field(default=None, unique=True)
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None


class IdempotencyRecord(SQLModel, table=True):
    """Stored in the same transaction as the side effect it describes."""

    key: str = Field(primary_key=True)
    tool: str
    args_hash: str
    response: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)


class AuditEvent(SQLModel, table=True):
    """One row per decision. Text is redacted before it reaches this table."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)
    run_id: str | None = Field(default=None, index=True)
    actor: str
    channel: str
    event_type: str
    tool: str | None = None
    risk_tier: str | None = None
    decision: str = Field(index=True)
    rules: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    detail: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    latency_ms: float | None = None
