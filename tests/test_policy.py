import pytest

from guardrails.policy import (
    TOOL_TIERS,
    Decision,
    PolicyContext,
    RiskTier,
    classify,
    evaluate,
)
from mcp_server.tools import TOOLS
from settings import Settings

SETTINGS = Settings(_env_file=None)


def refund(amount: int, **context) -> str:
    facts = PolicyContext(**({"invoice_remaining_cents": 1_000_000} | context))
    return evaluate("issue_refund", {"amount_cents": amount}, facts, SETTINGS).rule


def test_every_tool_has_a_tier():
    assert set(TOOL_TIERS) == set(TOOLS)


def test_unclassified_tool_is_blocked():
    assert evaluate("new_tool", {}, PolicyContext(), SETTINGS).decision is Decision.BLOCK


@pytest.mark.parametrize(
    ("current", "target", "tier"),
    [
        ("active", "restricted", RiskTier.REVERSIBLE_WRITE),
        ("restricted", "active", RiskTier.REVERSIBLE_WRITE),
        ("active", "suspended", RiskTier.HIGH_IMPACT),
        ("suspended", "active", RiskTier.HIGH_IMPACT),
        ("active", "closed", RiskTier.HIGH_IMPACT),
    ],
)
def test_status_change_tier_depends_on_both_ends(current, target, tier):
    context = PolicyContext(account_status=current)
    assert classify("update_account_status", {"status": target}, context) is tier


@pytest.mark.parametrize(
    ("amount", "context", "rule"),
    [
        (50_000, {}, "HIGH_IMPACT_APPROVAL"),
        (50_001, {}, "REFUND_HARD_CAP"),
        (100, {"invoice_remaining_cents": 100}, "HIGH_IMPACT_APPROVAL"),
        (101, {"invoice_remaining_cents": 100}, "REFUND_EXCEEDS_INVOICE"),
        (100, {"invoice_remaining_cents": None}, "REFUND_INVOICE_MISMATCH"),
        (10_000, {"refunded_last_24h_cents": 70_000}, "HIGH_IMPACT_APPROVAL"),
        (10_001, {"refunded_last_24h_cents": 70_000}, "REFUND_DAILY_CAP"),
    ],
)
def test_refund_limits_at_their_boundaries(amount, context, rule):
    assert refund(amount, **context) == rule
