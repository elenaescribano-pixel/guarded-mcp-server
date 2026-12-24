"""PII redaction for emails, IBANs and phone numbers.

When a match is uncertain the code redacts: losing a harmless number in a log is
cheaper than storing personal data in it.
"""

import re
from collections.abc import Callable
from typing import Any

from guardrails.text import map_strings, normalize

_EMAIL = re.compile(r"[\w.%+'-]+@[\w-]+(?:\.[\w-]+)+")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2}\d{2}(?:[ -]?[A-Za-z0-9]){11,30}")
_PHONE = re.compile(r"(?<![\w-])\+?\(?\d(?:[ ().-]{0,2}\d){8,18}(?!\w)")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?!\d)")


def redact_text(text: str) -> str:
    text = _EMAIL.sub("[EMAIL]", normalize(text))
    text = _scan(_IBAN, text, _iban_length, "[IBAN]")
    return _scan(_PHONE, text, _phone_length, "[PHONE]")


def redact(value: Any) -> Any:
    """Redact every string inside a JSON-like value."""
    return map_strings(value, redact_text)


def _scan(pattern: re.Pattern[str], text: str, measure: Callable[[str], int], label: str) -> str:
    """Replace matches, resuming right after the redacted part.

    A greedy match can swallow the start of the next value. Resuming at the measured
    end, rather than at the end of the match, keeps adjacent values from leaking.
    """
    output, position = [], 0
    while match := pattern.search(text, position):
        length = measure(match.group())
        output.append(text[position : match.start()])
        if length:
            output.append(label)
            position = match.start() + length
        else:
            skip = _ISO_DATE.match(match.group())
            position = match.start() + (skip.end() if skip else 1)
            output.append(text[match.start() : position])
    return "".join(output) + text[position:]


def _phone_length(candidate: str) -> int:
    return 0 if _ISO_DATE.match(candidate) else len(candidate)


def _iban_length(candidate: str) -> int:
    """Length of the IBAN at the start of the candidate, or 0 if it is not one."""
    ends = [i + 1 for i, char in enumerate(candidate) if char.isalnum()]
    for size in range(min(len(ends), 34), 14, -1):
        if _iban_checksum_ok(candidate[: ends[size - 1]]):
            return ends[size - 1]
    # A mistyped IBAN fails the checksum but is still personal data.
    looks_like_iban = candidate[:2].isupper() and sum(c.isdigit() for c in candidate) >= 10
    return len(candidate) if looks_like_iban else 0


def _iban_checksum_ok(candidate: str) -> bool:
    compact = re.sub(r"[ -]", "", candidate).upper()
    rearranged = compact[4:] + compact[:4]
    return int("".join(str(int(char, 36)) for char in rearranged)) % 97 == 1
