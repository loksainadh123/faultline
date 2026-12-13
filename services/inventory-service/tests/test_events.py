"""Consumer side of the payment contracts, plus the rejection rules."""

import json
import uuid

import pytest
from jsonschema import Draft202012Validator

from inventory_service.events import InvalidEventError, parse_payment_event

from .conftest import CONTRACTS, EXAMPLE_ORDER_ID


def example(kind: str) -> bytes:
    return (CONTRACTS / "examples" / f"{kind}.v1.json").read_bytes()


@pytest.mark.parametrize("kind", ["payment-succeeded", "payment-failed"])
def test_the_contract_examples_match_their_schemas(kind: str) -> None:
    # If an example drifted from its schema, the parse tests below would prove nothing.
    schema = json.loads((CONTRACTS / "schemas" / f"{kind}.v1.schema.json").read_text())
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)

    assert list(validator.iter_errors(json.loads(example(kind)))) == []


def test_parses_payment_succeeded() -> None:
    outcome = parse_payment_event(example("payment-succeeded"))

    assert outcome.succeeded is True
    assert outcome.order_id == uuid.UUID(EXAMPLE_ORDER_ID)
    assert outcome.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"


def test_parses_payment_failed() -> None:
    outcome = parse_payment_event(example("payment-failed"))

    assert outcome.succeeded is False
    assert outcome.order_id == uuid.UUID(EXAMPLE_ORDER_ID)


def test_ignores_unknown_fields() -> None:
    event = json.loads(example("payment-failed"))
    event["new_field"] = 1
    event["payload"]["another"] = "x"

    assert parse_payment_event(json.dumps(event).encode()).succeeded is False


@pytest.mark.parametrize(
    "value",
    [
        None,
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"event_type": "OrderCreated", "event_id": "x", "payload": {}}',
        b'{"event_type": "PaymentFailed", "event_id": "not-a-uuid", "payload": {}}',
    ],
)
def test_rejects_garbage(value: bytes | None) -> None:
    with pytest.raises(InvalidEventError):
        parse_payment_event(value)


def test_rejects_a_missing_order_id() -> None:
    event = json.loads(example("payment-failed"))
    del event["payload"]["order_id"]

    with pytest.raises(InvalidEventError):
        parse_payment_event(json.dumps(event).encode())
