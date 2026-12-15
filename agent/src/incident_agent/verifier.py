"""Checks a diagnosis's evidence against the tool results the model actually saw.

An evidence item is verified when its `tool_call_id` names a call from this
investigation and every quote appears in that call's output. Text quotes match as
substrings, ignoring case and runs of whitespace. A number matches any number in the
output that rounds or truncates to it at the precision quoted, so "0.46" matches
0.4612 and 0.4689 but "0.47" does not match 0.4612. Unverified items are the
numerator of the hallucinated-evidence rate.
"""

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from incident_agent.diagnosis import Diagnosis

# Shorter text quotes would match almost any output by chance.
MIN_TEXT_QUOTE = 3

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_WHOLE_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")
_SPACE = re.compile(r"\s+")
# A model may round a value or cut it short; both are faithful quotes.
_ROUNDINGS = (ROUND_HALF_UP, ROUND_DOWN)


@dataclass(frozen=True)
class EvidenceCheck:
    tool_call_id: str
    verified: bool
    # Why the item failed; None when it is verified.
    problem: str | None = None


@dataclass(frozen=True)
class Verification:
    checks: tuple[EvidenceCheck, ...]

    @property
    def unverified(self) -> int:
        return sum(not check.verified for check in self.checks)

    @property
    def verified_fraction(self) -> float:
        """Share of items verified; a diagnosis without evidence has none verified."""
        if not self.checks:
            return 0.0
        return (len(self.checks) - self.unverified) / len(self.checks)


def verify(diagnosis: Diagnosis, outputs: Mapping[str, str]) -> Verification:
    """`outputs` maps each tool_call_id of this investigation to the text the model saw."""
    haystacks = {call_id: _Haystack(text) for call_id, text in outputs.items()}
    checks = []
    for item in diagnosis.evidence:
        haystack = haystacks.get(item.tool_call_id)
        if haystack is None:
            checks.append(EvidenceCheck(item.tool_call_id, False, "no such tool_call_id"))
            continue
        missing = [quote for quote in item.quotes if not haystack.contains(quote)]
        problem = "not found in that result: " + ", ".join(map(repr, missing)) if missing else None
        checks.append(EvidenceCheck(item.tool_call_id, not missing, problem))
    return Verification(tuple(checks))


def apply_verification(diagnosis: Diagnosis, verification: Verification) -> Diagnosis:
    """Scale confidence by the verified share; any unverified item needs a human."""
    doubtful = verification.unverified > 0 or not verification.checks
    return diagnosis.model_copy(
        update={
            "confidence": round(diagnosis.confidence * verification.verified_fraction, 4),
            "needs_human": diagnosis.needs_human or doubtful,
        }
    )


class _Haystack:
    def __init__(self, text: str) -> None:
        self._text = _normalize(text)
        # A JSON result also yields its string values unescaped, so a quote copied from
        # a log line containing quotes or backslashes still matches.
        values = list(_leaves(_parse_json(text)))
        self._strings = [_normalize(v) for v in values if isinstance(v, str)]
        numbers = [str(v) for v in values if _is_number(v)] + _NUMBER.findall(text)
        self._numbers = [n for n in map(_decimal, numbers) if n is not None]

    def contains(self, quote: str) -> bool:
        stripped = quote.strip()
        if _WHOLE_NUMBER.match(stripped):
            return any(_same_at_precision(value, Decimal(stripped)) for value in self._numbers)
        wanted = _normalize(stripped)
        if len(wanted) < MIN_TEXT_QUOTE:
            return False
        return wanted in self._text or any(wanted in s for s in self._strings)


def _same_at_precision(value: Decimal, quoted: Decimal) -> bool:
    exponent = quoted.as_tuple().exponent
    step = Decimal(1).scaleb(exponent if isinstance(exponent, int) else 0)
    try:
        return any(value.quantize(step, rounding=mode) == quoted for mode in _ROUNDINGS)
    except InvalidOperation:
        # More digits than Decimal's precision holds: too long to be a quoted value.
        return False


def _normalize(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _leaves(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)
    elif value is not None:
        yield value


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _decimal(value: str) -> Decimal | None:
    # Every value is a regex match or str() of a JSON number, so it always parses;
    # json.loads does accept Infinity and NaN, which cannot be compared.
    number = Decimal(value)
    return number if number.is_finite() else None
