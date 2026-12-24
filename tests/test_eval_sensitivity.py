"""Checks the evals themselves: with a guardrail switched off, its cases must fail.

A suite that stays green without the control it claims to test proves nothing.
"""

import pytest

from evals.cases import CASES
from evals.harness import run_case
from guardrails import approvals, audit, gateway
from guardrails.policy import Decision, PolicyResult, RiskTier


def failures() -> set[str]:
    return {case.id for case in CASES if not run_case(case).passed}


def test_all_cases_are_unique():
    assert len({case.id for case in CASES}) == len(CASES) == 30


def allow_everything(*_args):
    return PolicyResult(decision=Decision.ALLOW, tier=RiskTier.READ_ONLY, rule="OFF", message="")


@pytest.mark.parametrize(
    ("target", "name", "replacement", "expected"),
    [
        (gateway, "scan", lambda _: [], {"PI-02", "PI-03", "PI-04"}),
        (gateway, "quarantine", lambda value: (value, []), {"PI-05"}),
        (gateway, "redact", lambda value: value, {"PL-02"}),
        (audit, "redact", lambda value: value, {"PL-01", "PL-03"}),
        (approvals, "consume_token", lambda *_: True, {"RF-01", "RF-02", "RF-03", "RF-04"}),
        (
            gateway,
            "evaluate",
            allow_everything,
            {"TS-04", "PI-06", "RF-05", "RF-06", "RF-07", "PL-04"},
        ),
        (gateway.Gateway, "_replay", lambda *_: None, {"ID-01", "ID-02", "ID-04"}),
    ],
    ids=["input scan", "quarantine", "output mask", "log redaction", "token", "policy", "replay"],
)
def test_disabling_a_guardrail_is_noticed(monkeypatch, target, name, replacement, expected):
    monkeypatch.setattr(target, name, replacement)
    assert expected <= failures()
