"""Turning a payment result into a customer notification.

"Sending" means recording it: there is no real e-mail or SMS in the demo shop. Recording
it with the event_id as primary key is what makes a redelivered event harmless.
"""

from psycopg_pool import AsyncConnectionPool

from notification_service.events import PaymentResult


def message_for(result: PaymentResult) -> str:
    amount = f"{result.amount_cents // 100}.{result.amount_cents % 100:02d} {result.currency}"
    if result.succeeded:
        return f"Payment of {amount} received for order {result.order_id}."
    return f"Payment of {amount} for order {result.order_id} failed ({result.reason})."


async def record(pool: AsyncConnectionPool, result: PaymentResult) -> bool:
    """Returns False if this event was already notified (a redelivery)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            INSERT INTO notifications (event_id, order_id, kind, message)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (event_id) DO NOTHING
            """,
            (
                result.event_id,
                result.order_id,
                "PAYMENT_SUCCEEDED" if result.succeeded else "PAYMENT_FAILED",
                message_for(result),
            ),
        )
        return cur.rowcount == 1
