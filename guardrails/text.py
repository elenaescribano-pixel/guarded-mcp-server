"""Text normalisation and recursive traversal shared by the text guardrails."""

import re
import unicodedata
from collections.abc import Callable
from typing import Any

_INVISIBLE = re.compile("[\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def normalize(text: str) -> str:
    """Fold look-alike forms (full width letters, zero width characters) to plain text."""
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))


def map_strings(value: Any, transform: Callable[[str], str]) -> Any:
    """Apply transform to every string, including dictionary keys, in a JSON-like value."""
    if isinstance(value, str):
        return transform(value)
    if isinstance(value, dict):
        return {map_strings(k, transform): map_strings(v, transform) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [map_strings(item, transform) for item in value]
    return value
