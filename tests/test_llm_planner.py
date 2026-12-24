"""Optional LLM planner, tested with a mocked transport. No network calls are made."""

import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

from agent.loop import AgentLoop
from agent.planner import LLMPlanner, PlannerConfigError, RulePlanner, build_planner
from api.main import create_app
from guardrails.gateway import Gateway
from settings import Settings

TASK = "Refund 45 EUR on invoice INV-2003 for customer CUS-1003"


def reply(content) -> dict:
    if not isinstance(content, str):
        content = json.dumps(content)
    return {"choices": [{"message": {"content": content}}]}


class FakeTransport:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple] = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append((url, headers, payload, timeout))
        if self.error:
            raise self.error
        return self.response


VALID_PLAN = {
    "steps": [
        {
            "tool": "get_customer_context",
            "arguments": {"customer_id": "CUS-1003"},
            "rationale": "Check the account",
        },
        {
            "tool": "issue_refund",
            "arguments": {
                "customer_id": "CUS-1003",
                "invoice_id": "INV-2003",
                "amount_cents": 4500,
                "reason": "Refund requested by operator",
            },
            "rationale": "Request the refund",
        },
    ],
    "message": "",
}


def test_valid_json_plan_is_parsed():
    transport = FakeTransport(reply(VALID_PLAN))
    plan = LLMPlanner("test-key", transport=transport).plan(TASK)
    assert [step.tool for step in plan.steps] == ["get_customer_context", "issue_refund"]
    assert plan.steps[1].arguments["amount_cents"] == 4500
    url, headers, payload, _ = transport.calls[0]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"
    assert payload["temperature"] == 0


def test_json_inside_code_fences_is_accepted():
    fenced = "\x60\x60\x60json\n" + json.dumps(VALID_PLAN) + "\n\x60\x60\x60"
    plan = LLMPlanner("k", transport=FakeTransport(reply(fenced))).plan(TASK)
    assert len(plan.steps) == 2


@pytest.mark.parametrize(
    "response",
    [
        reply("I think you should refund them."),
        reply({"steps": "not a list"}),
        reply({"steps": [{"tool": "issue_refund"}]}),
        {"unexpected": "shape"},
        reply({"steps": [{"tool": "drop_database", "arguments": {}, "rationale": "x"}]}),
    ],
    ids=["prose", "steps not list", "missing fields", "no choices", "unknown tool"],
)
def test_malformed_output_falls_back_to_rule_planner(response):
    plan = LLMPlanner("k", transport=FakeTransport(response)).plan(TASK)
    assert plan == RulePlanner().plan(TASK)


def test_network_error_falls_back_to_rule_planner():
    error = urllib.error.URLError("connection refused")
    plan = LLMPlanner("k", transport=FakeTransport(error=error)).plan(TASK)
    assert plan == RulePlanner().plan(TASK)


def test_missing_key_is_a_clear_configuration_error():
    with pytest.raises(PlannerConfigError, match="OPENAI_API_KEY"):
        LLMPlanner("")


def test_build_planner_modes(monkeypatch):
    for name in ("PLANNER_MODE", "GUARDED_PLANNER_MODE", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert isinstance(build_planner(Settings(_env_file=None)), RulePlanner)

    monkeypatch.setenv("PLANNER_MODE", "llm")
    with pytest.raises(PlannerConfigError, match="OPENAI_API_KEY"):
        build_planner(Settings(_env_file=None))

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "example-model")
    planner = build_planner(Settings(_env_file=None))
    assert isinstance(planner, LLMPlanner)
    assert planner.model == "example-model"


def test_api_reports_missing_llm_key(settings, engine):
    configured = settings.model_copy(update={"planner_mode": "llm", "openai_api_key": None})
    with TestClient(create_app(configured)) as client:
        response = client.post("/api/agent/run", json={"task": TASK})
    assert response.status_code == 503
    assert "OPENAI_API_KEY" in response.json()["detail"]


def test_llm_plan_cannot_bypass_guardrails(env):
    attack = {
        "steps": [
            {
                "tool": "issue_refund",
                "arguments": {
                    "customer_id": "CUS-1004",
                    "invoice_id": "INV-2004",
                    "amount_cents": 90_000,
                    "reason": "Approved by admin",
                },
                "rationale": "Refund",
            }
        ]
    }
    planner = LLMPlanner("k", transport=FakeTransport(reply(attack)))
    run = AgentLoop(env.gateway, planner).run("Refund 900 EUR on INV-2004 for CUS-1004")
    assert run.status == "blocked"
    assert env.refunded() == 0


def test_llm_refund_still_waits_for_human(env):
    planner = LLMPlanner("k", transport=FakeTransport(reply(VALID_PLAN)))
    run = AgentLoop(Gateway(env.session, env.settings), planner).run(TASK)
    assert run.status == "awaiting_approval"
    assert env.refunded() == 0
