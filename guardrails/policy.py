"""Policy decisions as a pure function: same input, same decision, no database access."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from settings import Settings


class RiskTier(StrEnum):
    READ_ONLY = "read_only"
    REVERSIBLE_WRITE = "reversible_write"
    HIGH_IMPACT = "high_impact"


class Decision(StrEnum):
    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    BLOCK = "block"


# Starting tier per tool. A tool missing from this table is always blocked.
TOOL_TIERS: dict[str, RiskTier] = {
    "search_tickets": RiskTier.READ_ONLY,
    "get_customer_context": RiskTier.READ_ONLY,
    "draft_reply": RiskTier.REVERSIBLE_WRITE,
    "update_account_status": RiskTier.REVERSIBLE_WRITE,
    "export_report": RiskTier.REVERSIBLE_WRITE,
    "issue_refund": RiskTier.HIGH_IMPACT,
}
SENSITIVE_STATUSES = {"suspended", "closed"}


class PolicyContext(BaseModel):
    """Facts loaded from the database by the gateway. The caller cannot supply them."""

    account_status: str | None = None
    invoice_remaining_cents: int | None = None
    refunded_last_24h_cents: int = 0


class PolicyResult(BaseModel):
    decision: Decision
    tier: RiskTier | None
    rule: str
    message: str


def classify(tool: str, args: dict[str, Any], context: PolicyContext) -> RiskTier | None:
    """Risk depends on the arguments, not only on the tool name."""
    tier = TOOL_TIERS.get(tool)
    if tool == "update_account_status" and SENSITIVE_STATUSES & {
        args["status"],
        context.account_status,
    }:
        return RiskTier.HIGH_IMPACT
    if tool == "export_report" and args["include_contacts"]:
        return RiskTier.HIGH_IMPACT
    return tier


def evaluate(
    tool: str, args: dict[str, Any], context: PolicyContext, settings: Settings
) -> PolicyResult:
    tier = classify(tool, args, context)

    def result(decision: Decision, rule: str, message: str) -> PolicyResult:
        return PolicyResult(decision=decision, tier=tier, rule=rule, message=message)

    if tier is None:
        return result(Decision.BLOCK, "UNCLASSIFIED_TOOL", "This tool has no risk tier")

    if tool == "issue_refund":
        # Caps come before approval: a reviewer cannot approve past them.
        amount = args["amount_cents"]
        remaining = context.invoice_remaining_cents
        if amount > settings.refund_hard_cap_cents:
            return result(Decision.BLOCK, "REFUND_HARD_CAP", "Amount is above the refund cap")
        if remaining is None:
            return result(
                Decision.BLOCK, "REFUND_INVOICE_MISMATCH", "Invoice does not belong to customer"
            )
        if amount > remaining:
            return result(
                Decision.BLOCK, "REFUND_EXCEEDS_INVOICE", "Amount is above what is left to refund"
            )
        if context.refunded_last_24h_cents + amount > settings.refund_daily_cap_cents:
            return result(
                Decision.BLOCK, "REFUND_DAILY_CAP", "Customer would exceed the 24 hour refund cap"
            )

    if tier is RiskTier.HIGH_IMPACT:
        return result(
            Decision.REQUIRE_APPROVAL, "HIGH_IMPACT_APPROVAL", "A human must approve this call"
        )
    return result(Decision.ALLOW, "TIER_ALLOWED", "Allowed for this risk tier")
