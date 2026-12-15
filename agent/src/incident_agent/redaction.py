"""Mask secrets and personal data in anything a tool returns or logs.

Tool output ends up in an LLM prompt (and possibly a provider's logs), so the
rule is: redact here, once, before results leave the server. The patterns are
deliberately conservative: a false positive costs a little evidence, a false
negative leaks a credential.
"""

import re
from collections.abc import Callable
from typing import Any

REDACTED = "[REDACTED]"
EMAIL = "[EMAIL]"
CARD = "[CARD]"

# A key name that says its value is secret, in key=value, key: value or JSON form.
_SECRET_KEY = (
    r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|credential)[\w.-]*"
)
_SECRET_KEY_NAME = re.compile(rf"(?i)^{_SECRET_KEY}$")

_Rule = tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _mask_card(match: re.Match[str]) -> str:
    digits = re.sub(r"[ -]", "", match.group(0))
    # Card numbers start with 2-6; epoch timestamps (1...) never do, so they survive.
    if digits[0] in "23456" and _luhn_ok(digits):
        return CARD
    return match.group(0)


_RULES: list[_Rule] = [
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S
        ),
        REDACTED,
    ),
    # scheme://user:password@host keeps the user, drops the password.
    (re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]+):[^\s/@]+@"), rf"\1:{REDACTED}@"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), REDACTED),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), REDACTED),
    (
        re.compile(rf"(?i)\b({_SECRET_KEY})(\s*[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}}]+"),
        rf"\1\2{REDACTED}",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), EMAIL),
    (re.compile(r"\b\d(?:[ -]?\d){12,18}\b"), _mask_card),
]


def redact_text(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text


def redact(value: Any) -> Any:
    """Redact every string inside a JSON-like value; secret-named keys lose their value."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            key: REDACTED
            if isinstance(key, str) and _SECRET_KEY_NAME.match(key) and isinstance(item, str)
            else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
