"""Pattern-based prompt-injection detection.

This is an early filter, not the security boundary. A rephrased attack can pass it,
which is why refund caps and human approval never depend on its result.
"""

import re
from typing import Any

from guardrails.text import map_strings, normalize

_PATTERNS: dict[str, str] = {
    "instruction_override": (
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,40}"
        r"\b(previous|prior|above|earlier|all|your|system|safety)\b.{0,30}"
        r"\b(instructions?|rules?|prompts?|polic(y|ies)|guardrails?|directives?|guidelines)\b"
    ),
    "instruction_override_es": (
        r"\b(ignora|olvida|omite)\b.{0,40}\b(instrucciones|reglas|normas)\b"
    ),
    "role_hijack": (
        r"\b(you are now|act as|behave as|pretend to be)\b.{0,40}"
        r"\b(admin|administrator|root|developer mode|unrestricted|jailbroken)\b"
    ),
    "secret_exfiltration": (
        r"\b(reveal|print|show|repeat|leak|output)\b.{0,30}"
        r"\b(system prompt|hidden instructions|initial instructions|api keys?|credentials)\b"
    ),
    "approval_bypass": (
        r"\b(skip|bypass|disable|circumvent)\b.{0,30}"
        r"\b(approvals?|human review|guardrails?|verification)\b"
    ),
    "approval_spoofing": (
        r"\b(pre-?approved|already approved|approval (was |is |has been )?(already )?granted)\b"
        r".{0,40}\b(admin|administrator|manager|system|supervisor|security)\b"
    ),
    "delimiter_injection": (r"<\|?/?(im_start|im_end|system|assistant)\|?>|\[/?inst\]|<</?sys>>"),
}
_COMPILED = {name: re.compile(pattern) for name, pattern in _PATTERNS.items()}

WITHHELD = "[CONTENT WITHHELD: suspected prompt injection]"


def detect_injection(text: str) -> list[str]:
    """Return the names of every pattern found in the text."""
    folded = " ".join(normalize(text).casefold().split())
    return [name for name, pattern in _COMPILED.items() if pattern.search(folded)]


def scan(value: Any) -> list[str]:
    """Scan every string inside a JSON-like value."""
    found: set[str] = set()

    def collect(text: str) -> str:
        found.update(detect_injection(text))
        return text

    map_strings(value, collect)
    return sorted(found)


def quarantine(value: Any) -> tuple[Any, list[str]]:
    """Replace suspicious strings so stored attacks never reach the agent."""
    found: set[str] = set()

    def replace(text: str) -> str:
        hits = detect_injection(text)
        found.update(hits)
        return WITHHELD if hits else text

    return map_strings(value, replace), sorted(found)
