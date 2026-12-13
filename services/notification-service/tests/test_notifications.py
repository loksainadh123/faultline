import uuid

import pytest

from notification_service.events import PaymentResult
from notification_service.notifications import message_for

ORDER = uuid.UUID("0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b")


def result(amount_cents: int, *, succeeded: bool = True) -> PaymentResult:
    return PaymentResult(
        event_id=uuid.uuid4(),
        order_id=ORDER,
        succeeded=succeeded,
        amount_cents=amount_cents,
        currency="USD",
        reason=None if succeeded else "CARD_DECLINED",
        trace_id=None,
    )


@pytest.mark.parametrize(
    ("cents", "shown"), [(5497, "54.97"), (5005, "50.05"), (100, "1.00"), (7, "0.07")]
)
def test_amounts_are_shown_from_integer_cents(cents: int, shown: str) -> None:
    assert message_for(result(cents)) == f"Payment of {shown} USD received for order {ORDER}."


def test_a_failure_names_the_reason() -> None:
    assert message_for(result(1999, succeeded=False)) == (
        f"Payment of 19.99 USD for order {ORDER} failed (CARD_DECLINED)."
    )
