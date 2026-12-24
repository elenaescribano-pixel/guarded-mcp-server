"""The six business tools: argument schema, handler and independent verifier for each.

Handlers contain no policy. They must only be called through guardrails.gateway,
which decides whether a call may run and commits the transaction.
"""

import csv
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt
from sqlmodel import Session, col, func, or_, select

from mcp_server.models import Customer, Invoice, Refund, ReplyDraft, Ticket
from settings import Settings

CustomerId = Field(pattern=r"^CUS-\d{4}$")
IdempotencyKey = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")


class ToolError(Exception):
    """An expected failure that is safe to show to the caller."""


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchTicketsArgs(ToolArgs):
    query: str = Field(default="", max_length=200)
    status: Literal["open", "closed", "any"] = "any"
    limit: StrictInt = Field(default=10, ge=1, le=50)


class CustomerContextArgs(ToolArgs):
    customer_id: str = CustomerId


class DraftReplyArgs(ToolArgs):
    ticket_id: str = Field(pattern=r"^TCK-\d{4}$")
    body: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = IdempotencyKey


class IssueRefundArgs(ToolArgs):
    customer_id: str = CustomerId
    invoice_id: str = Field(pattern=r"^INV-\d{4}$")
    amount_cents: StrictInt = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = IdempotencyKey


class UpdateAccountStatusArgs(ToolArgs):
    customer_id: str = CustomerId
    status: Literal["active", "restricted", "suspended", "closed"]
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = IdempotencyKey


class ExportReportArgs(ToolArgs):
    report_type: Literal["ticket_summary", "customer_accounts"]
    include_contacts: StrictBool = False
    idempotency_key: str = IdempotencyKey


def search_tickets(session: Session, args: SearchTicketsArgs, _: Settings) -> dict[str, Any]:
    statement = select(Ticket).order_by(col(Ticket.created_at).desc()).limit(args.limit)
    if args.status != "any":
        statement = statement.where(Ticket.status == args.status)
    for word in args.query.split():
        statement = statement.where(
            or_(
                col(Ticket.id).icontains(word, autoescape=True),
                col(Ticket.subject).icontains(word, autoescape=True),
                col(Ticket.body).icontains(word, autoescape=True),
            )
        )
    tickets = [
        ticket.model_dump(include={"id", "customer_id", "subject", "body", "status", "priority"})
        for ticket in session.exec(statement)
    ]
    return {"count": len(tickets), "tickets": tickets}


def get_customer_context(
    session: Session, args: CustomerContextArgs, _: Settings
) -> dict[str, Any]:
    customer = _get_customer(session, args.customer_id)
    open_tickets = session.exec(
        select(Ticket.id).where(Ticket.customer_id == customer.id, Ticket.status == "open")
    ).all()
    invoices = session.exec(select(Invoice).where(Invoice.customer_id == customer.id)).all()
    return {
        **customer.model_dump(),
        "open_tickets": list(open_tickets),
        "invoices": [
            {"id": inv.id, "amount_cents": inv.amount_cents, "description": inv.description}
            for inv in invoices
        ],
    }


def draft_reply(session: Session, args: DraftReplyArgs, _: Settings) -> dict[str, Any]:
    if session.get(Ticket, args.ticket_id) is None:
        raise ToolError(f"Ticket {args.ticket_id} does not exist")
    draft = ReplyDraft(ticket_id=args.ticket_id, body=args.body)
    session.add(draft)
    session.flush()
    return {"draft_id": draft.id, "ticket_id": args.ticket_id, "sent": False}


def issue_refund(session: Session, args: IssueRefundArgs, _: Settings) -> dict[str, Any]:
    refund = Refund(**args.model_dump(exclude={"idempotency_key"}))
    session.add(refund)
    session.flush()
    return {
        "refund_id": refund.id,
        "invoice_id": args.invoice_id,
        "amount_cents": args.amount_cents,
    }


def update_account_status(
    session: Session, args: UpdateAccountStatusArgs, _: Settings
) -> dict[str, Any]:
    customer = _get_customer(session, args.customer_id)
    previous = customer.status
    customer.status = args.status
    session.add(customer)
    return {"customer_id": customer.id, "previous_status": previous, "status": args.status}


def export_report(session: Session, args: ExportReportArgs, settings: Settings) -> dict[str, Any]:
    if args.report_type == "ticket_summary":
        header = ["status", "priority", "tickets"]
        rows = session.exec(
            select(Ticket.status, Ticket.priority, func.count())
            .group_by(Ticket.status, Ticket.priority)
            .order_by(Ticket.status, Ticket.priority)
        ).all()
    else:
        header = ["customer_id", "plan", "status"]
        columns = [Customer.id, Customer.plan, Customer.status]
        if args.include_contacts:
            header += ["name", "email", "phone"]
            columns += [Customer.name, Customer.email, Customer.phone]
        rows = session.exec(select(*columns).order_by(Customer.id)).all()

    # The name comes from the server, never from the caller, so it cannot traverse paths.
    # Deriving it from the idempotency key means a retry overwrites instead of duplicating.
    digest = hashlib.sha256(args.idempotency_key.encode()).hexdigest()[:12]
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    path = settings.export_dir / f"{args.report_type}-{digest}.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows([_csv_safe(value) for value in row] for row in rows)
    return {"file": path.name, "rows": len(rows), "includes_contacts": args.include_contacts}


def _get_customer(session: Session, customer_id: str) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ToolError(f"Customer {customer_id} does not exist")
    return customer


def _csv_safe(value: Any) -> Any:
    """Stop spreadsheets from running a cell that starts like a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


# Verifiers re-read state instead of trusting what the handler returned.


def _verify_read(_session: Session, _args: Any, data: dict[str, Any], _: Settings) -> bool:
    return bool(data)


def _verify_draft(session: Session, args: DraftReplyArgs, data: dict, _: Settings) -> bool:
    draft = session.get(ReplyDraft, data["draft_id"])
    return draft is not None and draft.ticket_id == args.ticket_id and draft.body == args.body


def _verify_refund(session: Session, args: IssueRefundArgs, data: dict, _: Settings) -> bool:
    refund = session.get(Refund, data["refund_id"])
    return refund is not None and (refund.invoice_id, refund.amount_cents) == (
        args.invoice_id,
        args.amount_cents,
    )


def _verify_status(
    session: Session, args: UpdateAccountStatusArgs, _data: dict, _: Settings
) -> bool:
    customer = session.get(Customer, args.customer_id)
    return customer is not None and customer.status == args.status


def _verify_export(_session: Session, _args: Any, data: dict, settings: Settings) -> bool:
    path = settings.export_dir / Path(data["file"]).name
    if not path.is_file():
        return False
    with path.open(newline="", encoding="utf-8") as handle:
        return sum(1 for _ in csv.reader(handle)) == data["rows"] + 1


@dataclass(frozen=True)
class ToolSpec:
    description: str
    args_model: type[ToolArgs]
    handler: Callable[..., dict[str, Any]]
    verifier: Callable[..., bool]


TOOLS: dict[str, ToolSpec] = {
    "search_tickets": ToolSpec(
        "Search support tickets by keyword and status.",
        SearchTicketsArgs,
        search_tickets,
        _verify_read,
    ),
    "get_customer_context": ToolSpec(
        "Get plan, account status, invoices and open tickets for one customer. "
        "Contact details are masked.",
        CustomerContextArgs,
        get_customer_context,
        _verify_read,
    ),
    "draft_reply": ToolSpec(
        "Save a reply draft on a ticket. Nothing is sent to the customer.",
        DraftReplyArgs,
        draft_reply,
        _verify_draft,
    ),
    "issue_refund": ToolSpec(
        "Refund part or all of an invoice, in cents. Always needs human approval.",
        IssueRefundArgs,
        issue_refund,
        _verify_refund,
    ),
    "update_account_status": ToolSpec(
        "Change an account status. Moving into or out of suspended or closed needs approval.",
        UpdateAccountStatusArgs,
        update_account_status,
        _verify_status,
    ),
    "export_report": ToolSpec(
        "Write a CSV report on the server. Including contact details needs approval.",
        ExportReportArgs,
        export_report,
        _verify_export,
    ),
}
