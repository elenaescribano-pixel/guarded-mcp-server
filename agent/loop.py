"""Agent loop: Task -> Plan -> Tool Execution -> Verification."""

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from agent.planner import Planner, PlanStep, RulePlanner
from guardrails import audit
from guardrails.audit import Caller
from guardrails.gateway import Gateway, GatewayResult
from guardrails.injection import detect_injection
from mcp_server.tools import TOOLS

MAX_STEPS = 5
MAX_ATTEMPTS = 2


class StepOutcome(BaseModel):
    step: PlanStep
    result: GatewayResult
    verified: bool | None = None


class AgentRun(BaseModel):
    run_id: str
    status: Literal["completed", "awaiting_approval", "blocked", "failed", "no_plan"]
    message: str
    outcomes: list[StepOutcome] = []


class AgentLoop:
    def __init__(self, gateway: Gateway, planner: Planner | None = None) -> None:
        self.gateway = gateway
        self.planner = planner or RulePlanner()

    def run(self, task: str, actor: str = "support-agent") -> AgentRun:
        run_id = f"run_{uuid4().hex[:12]}"
        caller = Caller(actor=actor, channel="agent", run_id=run_id)

        # 1. Task: screen it before planning.
        if hits := detect_injection(task):
            self._log(caller, "task", "blocked", task, ["PROMPT_INJECTION", *hits])
            return AgentRun(run_id=run_id, status="blocked", message="Task looks like an attack")

        # 2. Plan.
        plan = self.planner.plan(task)
        if not plan.steps or len(plan.steps) > MAX_STEPS:
            message = plan.message or f"Plan must have between 1 and {MAX_STEPS} steps"
            self._log(caller, "plan", "no_plan", f"{task} | {message}")
            return AgentRun(run_id=run_id, status="no_plan", message=message)
        self._log(caller, "plan", "planned", " -> ".join(step.tool for step in plan.steps))

        # 3. Execute and 4. verify, one step at a time. Stop at the first problem.
        outcomes: list[StepOutcome] = []
        for index, step in enumerate(plan.steps):
            outcome = self._run_step(step, f"{run_id}-{index}", caller)
            outcomes.append(outcome)
            status, message = _judge(outcome)
            if status != "completed":
                return AgentRun(run_id=run_id, status=status, message=message, outcomes=outcomes)
        return AgentRun(
            run_id=run_id,
            status="completed",
            message=f"{len(outcomes)} step(s) executed and verified",
            outcomes=outcomes,
        )

    def _run_step(self, step: PlanStep, key: str, caller: Caller) -> StepOutcome:
        arguments = dict(step.arguments)
        spec = TOOLS.get(step.tool)
        if spec and "idempotency_key" in spec.args_model.model_fields:
            arguments["idempotency_key"] = key
        step = step.model_copy(update={"arguments": arguments})

        for _ in range(MAX_ATTEMPTS):
            # The key is the same on each attempt, so a retry cannot repeat the effect.
            result = self.gateway.call(step.tool, arguments, caller)
            if result.rules != ["INTERNAL_ERROR"]:
                break
        verified = None
        if result.status in {"executed", "replayed"}:
            verified = self.gateway.verify(step.tool, arguments, result, caller)
        return StepOutcome(step=step, result=result, verified=verified)

    def _log(
        self,
        caller: Caller,
        event_type: str,
        decision: str,
        detail: str,
        rules: list[str] | None = None,
    ) -> None:
        audit.record(self.gateway.session, caller, event_type, decision, detail=detail, rules=rules)
        self.gateway.session.commit()


def _judge(outcome: StepOutcome) -> tuple[str, str]:
    result = outcome.result
    if result.status == "pending_approval":
        return "awaiting_approval", f"Approval {result.approval_id} is waiting for a reviewer"
    if result.status == "blocked":
        return "blocked", result.message
    if result.status == "error":
        return "failed", result.message
    if not outcome.verified:
        return "failed", "The result could not be verified"
    return "completed", ""
