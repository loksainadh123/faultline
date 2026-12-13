"""Reading PaymentSucceeded / PaymentFailed v1 (contracts/schemas/payment-*.v1.schema.json).

Tolerant reader: only the fields this service uses are read, and unknown fields are ignored.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any


class InvalidEventError(ValueError):
    """The message can never be processed; it is logged and skipped."""


@dataclass(frozen=True)
class PaymentResult:
    event_id: uuid.UUID
    order_id: uuid.UUID
    succeeded: bool
    amount_cents: int
    currency: str
    reason: str | None
    trace_id: str | None


_EVENT_TYPES = {"PaymentSucceeded": True, "PaymentFailed": False}


def parse_payment_event(value: bytes | None) -> PaymentResult:
    if value is None:
        raise InvalidEventError("empty message")
    try:
        root = json.loads(value)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise InvalidEventError(f"not valid JSON: {e}") from e
    if not isinstance(root, dict):
        raise InvalidEventError("not a JSON object")
    event_type = root.get("event_type")
    if event_type not in _EVENT_TYPES:
        raise InvalidEventError(f"unexpected event_type: {event_type!r}")
    payload = root.get("payload")
    if not isinstance(payload, dict):
        raise InvalidEventError("missing payload")
    succeeded = _EVENT_TYPES[event_type]
    amount = payload.get("amount_cents")
    # bool is a subclass of int in Python, so exclude it explicitly.
    if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
        raise InvalidEventError("missing or invalid amount_cents")
    trace_id = root.get("trace_id")
    return PaymentResult(
        event_id=_uuid(root, "event_id"),
        order_id=_uuid(payload, "order_id"),
        succeeded=succeeded,
        amount_cents=amount,
        currency=_text(payload, "currency"),
        reason=None if succeeded else _text(payload, "reason"),
        trace_id=trace_id if isinstance(trace_id, str) else None,
    )


def _text(node: dict[str, Any], field: str) -> str:
    value = node.get(field)
    if not isinstance(value, str) or not value:
        raise InvalidEventError(f"missing field: {field}")
    return value


def _uuid(node: dict[str, Any], field: str) -> uuid.UUID:
    value = _text(node, field)
    try:
        return uuid.UUID(value)
    except ValueError as e:
        raise InvalidEventError(f"not a UUID in field {field}: {value!r}") from e
