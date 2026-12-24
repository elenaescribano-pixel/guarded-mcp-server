"""Deterministic planner: turns a support task into a list of tool calls.

It uses rules instead of a language model so that every run can be reproduced without an
API key. The loop only depends on the Planner protocol, so a model-backed planner can
replace it. The guardrails would not change, because they never trust the planner.
"""

import re
from decimal import Decimal
from typing import Any, Protocol

from pydantic import BaseModel


class PlanStep(BaseModel):
    tool: str
    arguments: dict[str, Any]
    rationale: str


class Plan(BaseModel):
    steps: list[PlanStep] = []
    message: str = ""


class Planner(Protocol):
    def plan(self, task: str) -> Plan: ...


_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
_AMOUNT = re.compile(rf"(?<![\d.,-]){_NUMBER}\s*(?:EUR|euros?|\u20ac)", re.IGNORECASE)
_STATUS_VERBS = {
    "reactivate": "active",
    "activate": "active",
    "restrict": "restricted",
    "suspend": "suspended",
    "close": "closed",
}


class RulePlanner:
    def plan(self, task: str) -> Plan:
        text = " ".join(task.split())
        lowered = text.lower()
        customer = _find(r"\bCUS-\d{4}\b", text)
        ticket = _find(r"\bTCK-\d{4}\b", text)

        if re.match(r"(find|search|list|show|look up)\b.*\btickets?\b", lowered):
            return self._search(lowered)
        if re.search(r"\b(draft|write|reply|respond)\b", lowered):
            return self._draft(text, ticket)
        if re.search(r"\b(refund|reimburse)\b", lowered):
            return self._refund(text, customer)
        verb = re.search(rf"\b({'|'.join(_STATUS_VERBS)})\b", lowered)
        if verb and customer:
            return Plan(
                steps=[
                    _context_step(customer),
                    PlanStep(
                        tool="update_account_status",
                        arguments={
                            "customer_id": customer,
                            "status": _STATUS_VERBS[verb.group()],
                            "reason": f"Requested by operator: {text}"[:500],
                        },
                        rationale="Apply the requested account status",
                    ),
                ]
            )
        if re.search(r"\b(export|report)\b", lowered):
            accounts = re.search(r"\b(customers?|accounts?)\b", lowered)
            contacts = re.search(r"\b(contacts?|emails?|phones?)\b", lowered)
            return Plan(
                steps=[
                    PlanStep(
                        tool="export_report",
                        arguments={
                            "report_type": "customer_accounts" if accounts else "ticket_summary",
                            "include_contacts": bool(accounts and contacts),
                        },
                        rationale="Write the requested report",
                    )
                ]
            )
        if customer and re.search(r"\b(who|context|profile|summary|show|get)\b", lowered):
            return Plan(steps=[_context_step(customer)])
        return Plan(message="No supported action matches this task")

    @staticmethod
    def _search(lowered: str) -> Plan:
        status = _find(r"\b(open|closed)\b", lowered) or "any"
        topic = re.search(r"\b(?:about|mentioning|for)\s+(.+?)[.?!]?$", lowered)
        return Plan(
            steps=[
                PlanStep(
                    tool="search_tickets",
                    arguments={"query": topic.group(1) if topic else "", "status": status},
                    rationale="Find tickets that match the request",
                )
            ]
        )

    @staticmethod
    def _draft(text: str, ticket: str | None) -> Plan:
        if not ticket:
            return Plan(message="A reply needs a ticket ID, for example TCK-3001")
        wording = re.search(r"\bsaying:?\s+(.+)$", text, re.IGNORECASE)
        body = (
            wording.group(1)
            if wording
            else f"Hello, thank you for contacting us about {ticket}. We are reviewing it now."
        )
        return Plan(
            steps=[
                PlanStep(
                    tool="search_tickets",
                    arguments={"query": ticket, "status": "any"},
                    rationale="Read the ticket before replying",
                ),
                PlanStep(
                    tool="draft_reply",
                    arguments={"ticket_id": ticket, "body": body},
                    rationale="Save a draft for a human to send",
                ),
            ]
        )

    @staticmethod
    def _refund(text: str, customer: str | None) -> Plan:
        invoice = _find(r"\bINV-\d{4}\b", text)
        amounts = _AMOUNT.findall(text)
        if not (customer and invoice and len(amounts) == 1):
            # Never guess where money goes or how much of it.
            return Plan(message="A refund needs a customer ID, an invoice ID and one amount in EUR")
        return Plan(
            steps=[
                _context_step(customer),
                PlanStep(
                    tool="issue_refund",
                    arguments={
                        "customer_id": customer,
                        "invoice_id": invoice,
                        "amount_cents": int(Decimal(amounts[0].replace(",", "")) * 100),
                        "reason": f"Requested by operator: {text}"[:500],
                    },
                    rationale="Request the refund, which needs human approval",
                ),
            ]
        )


def _find(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group() if match else None


def _context_step(customer_id: str) -> PlanStep:
    return PlanStep(
        tool="get_customer_context",
        arguments={"customer_id": customer_id},
        rationale="Check the account before acting",
    )
