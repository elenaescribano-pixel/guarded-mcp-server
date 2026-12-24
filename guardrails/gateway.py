"""The single path between any caller and any tool.

Order: validate, scan for injection, replay known retries, apply policy, check approval,
run, sanitise the output, audit. The side effect, the spent token, the idempotency record
and the audit row are committed together or not at all.
"""

import hashlib
import json
import logging
from datetime import timedelta
from time import perf_counter
from typing import Any, Literal

from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from guardrails import approvals, audit
from guardrails.audit import Caller
from guardrails.injection import quarantine, scan
from guardrails.policy import TOOL_TIERS, Decision, PolicyContext, evaluate
from guardrails.redaction import redact
from mcp_server.models import Customer, IdempotencyRecord, Invoice, Refund, utcnow
from mcp_server.tools import TOOLS, ToolError
from settings import Settings

logger = logging.getLogger(__name__)

Status = Literal["executed", "replayed", "pending_approval", "blocked", "error"]


class GatewayResult(BaseModel):
    status: Status
    tool: str
    risk_tier: str | None = None
    rules: list[str] = []
    message: str = ""
    data: dict[str, Any] | None = None
    approval_id: int | None = None


class Gateway:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def call(
        self,
        tool: str,
        raw_args: dict[str, Any],
        caller: Caller,
        approval_token: str | None = None,
    ) -> GatewayResult:
        started = perf_counter()
        try:
            result = self._decide_and_run(tool, raw_args, caller, approval_token)
        except IntegrityError:
            # A concurrent request with the same idempotency key committed first.
            self.session.rollback()
            result = self._after_conflict(tool, raw_args)
        except ToolError as error:
            self.session.rollback()
            result = GatewayResult(
                status="error", tool=tool, rules=["TOOL_ERROR"], message=str(error)
            )
        except Exception as error:
            self.session.rollback()
            # Only the type is logged: exception text can contain customer data.
            logger.error("Tool %s failed with %s", tool, type(error).__name__)
            result = GatewayResult(
                status="error", tool=tool, rules=["INTERNAL_ERROR"], message="Internal tool error"
            )
        result.risk_tier = result.risk_tier or TOOL_TIERS.get(tool)
        audit.record(
            self.session,
            caller,
            "tool_call",
            result.status,
            tool=tool,
            risk_tier=result.risk_tier,
            rules=result.rules,
            detail=result.message,
            arguments=raw_args,
            latency_ms=round((perf_counter() - started) * 1000, 2),
        )
        self.session.commit()
        return result

    def verify(
        self, tool: str, raw_args: dict[str, Any], result: GatewayResult, caller: Caller
    ) -> bool:
        """Re-read the database to confirm that an executed call had its intended effect."""
        spec = TOOLS[tool]
        self.session.expire_all()
        args = spec.args_model.model_validate(raw_args)
        verified = spec.verifier(self.session, args, result.data or {}, self.settings)
        audit.record(
            self.session,
            caller,
            "verification",
            "verified" if verified else "verification_failed",
            tool=tool,
            risk_tier=result.risk_tier,
            detail="State matches the request" if verified else "State does not match the request",
        )
        self.session.commit()
        return verified

    def _decide_and_run(
        self, tool: str, raw_args: dict[str, Any], caller: Caller, token: str | None
    ) -> GatewayResult:
        def blocked(rules: list[str], message: str, tier: str | None = None) -> GatewayResult:
            return GatewayResult(
                status="blocked", tool=tool, rules=rules, message=message, risk_tier=tier
            )

        spec = TOOLS.get(tool)
        if spec is None:
            return blocked(["UNKNOWN_TOOL"], "Unknown tool")

        injected = scan(raw_args)
        if injected:
            return blocked(
                ["PROMPT_INJECTION", *injected], "Arguments contain a prompt-injection pattern"
            )
        try:
            args = spec.args_model.model_validate(raw_args)
        except ValidationError as error:
            fields = ", ".join(str(item["loc"][0]) for item in error.errors() if item["loc"])
            return blocked(["INVALID_ARGUMENTS"], f"Invalid arguments: {fields}")

        values = args.model_dump(mode="json")
        args_hash = _hash_call(tool, values)
        context = self._load_context(values)

        replay = self._replay(tool, values, args_hash)
        if replay:
            return replay

        policy = evaluate(tool, values, context, self.settings)
        if policy.decision is Decision.BLOCK:
            return blocked([policy.rule], policy.message, policy.tier)
        if policy.decision is Decision.REQUIRE_APPROVAL:
            if token is None:
                return self._request_approval(tool, values, args_hash, caller, policy)
            if not approvals.consume_token(self.session, token, tool, args_hash):
                return blocked(
                    ["INVALID_APPROVAL_TOKEN"],
                    "Token is unknown, expired, already used or issued for a different call",
                    policy.tier,
                )

        data = spec.handler(self.session, args, self.settings)
        data, withheld = quarantine(data)
        data = redact(data)
        if key := values.get("idempotency_key"):
            self.session.add(
                IdempotencyRecord(key=key, tool=tool, args_hash=args_hash, response=data)
            )
        self.session.flush()
        rules = [policy.rule, *(["OUTPUT_QUARANTINED", *withheld] if withheld else [])]
        return GatewayResult(
            status="executed",
            tool=tool,
            risk_tier=policy.tier,
            rules=rules,
            message="Executed, suspicious content withheld" if withheld else "Executed",
            data=data,
        )

    def _load_context(self, values: dict[str, Any]) -> PolicyContext:
        context = PolicyContext()
        if customer_id := values.get("customer_id"):
            # The row lock serialises writes for one customer on PostgreSQL. SQLite
            # ignores it because the whole transaction already holds the write lock.
            customer = self.session.exec(
                select(Customer).where(Customer.id == customer_id).with_for_update()
            ).first()
            context.account_status = customer.status if customer else None
        if invoice_id := values.get("invoice_id"):
            invoice = self.session.get(Invoice, invoice_id)
            if invoice and invoice.customer_id == customer_id:
                refunded = self._sum_refunds(Refund.invoice_id == invoice_id)
                context.invoice_remaining_cents = invoice.amount_cents - refunded
            context.refunded_last_24h_cents = self._sum_refunds(
                Refund.customer_id == customer_id,
                Refund.created_at > utcnow() - timedelta(hours=24),
            )
        return context

    def _sum_refunds(self, *conditions: Any) -> int:
        statement = select(func.coalesce(func.sum(Refund.amount_cents), 0)).where(*conditions)
        return int(self.session.exec(statement).one())

    def _replay(self, tool: str, values: dict[str, Any], args_hash: str) -> GatewayResult | None:
        key = values.get("idempotency_key")
        saved = self.session.get(IdempotencyRecord, key) if key else None
        if saved is None:
            return None
        if saved.args_hash != args_hash:
            return GatewayResult(
                status="blocked",
                tool=tool,
                rules=["IDEMPOTENCY_CONFLICT"],
                message="This idempotency key was already used for a different call",
            )
        return GatewayResult(
            status="replayed",
            tool=tool,
            rules=["IDEMPOTENT_REPLAY"],
            message="Already executed, returning the saved result",
            data=saved.response,
        )

    def _after_conflict(self, tool: str, raw_args: dict[str, Any]) -> GatewayResult:
        values = TOOLS[tool].args_model.model_validate(raw_args).model_dump(mode="json")
        return self._replay(tool, values, _hash_call(tool, values)) or GatewayResult(
            status="error", tool=tool, rules=["INTERNAL_ERROR"], message="Database conflict"
        )

    def _request_approval(
        self, tool: str, values: dict[str, Any], args_hash: str, caller: Caller, policy: Any
    ) -> GatewayResult:
        approval = approvals.request_approval(
            self.session, tool, args_hash, values, caller.actor, caller.run_id
        )
        rejected = approval.status == "rejected"
        waiting = (
            "Approved, repeat the call with its approval token"
            if approval.status == "approved"
            else policy.message
        )
        return GatewayResult(
            status="blocked" if rejected else "pending_approval",
            tool=tool,
            risk_tier=policy.tier,
            rules=["REJECTED_BY_REVIEWER"] if rejected else [policy.rule],
            message="A reviewer rejected this call" if rejected else waiting,
            approval_id=approval.id,
        )


def _hash_call(tool: str, values: dict[str, Any]) -> str:
    canonical = json.dumps([tool, values], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
