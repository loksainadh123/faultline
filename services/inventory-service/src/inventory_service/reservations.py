"""Reserving stock for an order, and committing or releasing the reservation later.

Stock rows use optimistic locking: read the row with its version, then update it only if
the version is still the same. If another transaction changed the row in between, the
update matches no row, the whole transaction is rolled back and retried.

For this particular change an atomic `available = available - q WHERE available >= q`
would also be race-free. Optimistic locking is the general pattern for read-modify-write,
where the new value is computed in application code from what was read.
"""

import asyncio
import enum
import logging
import random
import uuid
from dataclasses import dataclass

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
_BACKOFF_BASE_S = 0.005
_BACKOFF_CAP_S = 0.2


@dataclass(frozen=True)
class Item:
    sku: str
    quantity: int


class Outcome(enum.Enum):
    RESERVED = "RESERVED"
    """New reservation; the stock was taken."""
    ALREADY_RESERVED = "ALREADY_RESERVED"
    """The order already holds (or has committed) its reservation; nothing changed."""
    OUT_OF_STOCK = "OUT_OF_STOCK"
    """At least one item is short; nothing was reserved."""
    ALREADY_RELEASED = "ALREADY_RELEASED"
    """The order's reservation was released earlier (payment failed); it is not reopened."""


class UnknownSkuError(Exception):
    def __init__(self, sku: str) -> None:
        super().__init__(f"unknown sku: {sku}")
        self.sku = sku


class ContentionError(Exception):
    """Every attempt lost the race for a stock row. The caller may retry later."""


class _VersionConflictError(Exception):
    """Raised inside the transaction to roll it back; never leaves this module."""


class _OutOfStockError(Exception):
    """Raised inside the transaction to roll back items already taken."""


async def reserve(pool: AsyncConnectionPool, order_id: uuid.UUID, items: list[Item]) -> Outcome:
    """Reserves all items or none. Idempotent per order_id."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            async with pool.connection() as conn:
                return await _reserve_once(conn, order_id, items)
        except _VersionConflictError:
            log.info("stock changed concurrently, retrying", extra={"order_id": str(order_id)})
        except UniqueViolation:
            # Another request for the same order inserted its reservation first. The next
            # attempt sees it and answers ALREADY_RESERVED.
            pass
        # Random ("full jitter") backoff so the losers of a race don't collide again.
        await asyncio.sleep(random.uniform(0, min(_BACKOFF_CAP_S, _BACKOFF_BASE_S * 2**attempt)))
    raise ContentionError(f"could not reserve order {order_id} after {MAX_ATTEMPTS} attempts")


async def _reserve_once(conn: AsyncConnection, order_id: uuid.UUID, items: list[Item]) -> Outcome:
    try:
        async with conn.transaction():
            cur = await conn.execute(
                "SELECT status FROM reservations WHERE order_id = %s", (order_id,)
            )
            existing = await cur.fetchone()
            if existing is not None:
                return (
                    Outcome.ALREADY_RELEASED
                    if existing[0] == "RELEASED"
                    else Outcome.ALREADY_RESERVED
                )
            # A fixed order (by SKU) means two multi-item orders always touch rows in the
            # same sequence, so they can't deadlock each other.
            for item in sorted(items, key=lambda i: i.sku):
                await _take(conn, item)
            await conn.execute(
                "INSERT INTO reservations (order_id, status) VALUES (%s, 'RESERVED')",
                (order_id,),
            )
            async with conn.cursor() as cur:
                await cur.executemany(
                    "INSERT INTO reservation_items (order_id, sku, quantity) VALUES (%s, %s, %s)",
                    [(order_id, i.sku, i.quantity) for i in items],
                )
            return Outcome.RESERVED
    except _OutOfStockError:
        return Outcome.OUT_OF_STOCK


async def _take(conn: AsyncConnection, item: Item) -> None:
    cur = await conn.execute("SELECT available, version FROM stock WHERE sku = %s", (item.sku,))
    row = await cur.fetchone()
    if row is None:
        raise UnknownSkuError(item.sku)
    available, version = row
    if available < item.quantity:
        raise _OutOfStockError
    cur = await conn.execute(
        """
        UPDATE stock SET available = %s, version = version + 1
        WHERE sku = %s AND version = %s
        """,
        (available - item.quantity, item.sku, version),
    )
    if cur.rowcount == 0:
        raise _VersionConflictError


async def commit(pool: AsyncConnectionPool, order_id: uuid.UUID) -> bool:
    """Payment succeeded: the reserved stock is sold. Returns False if nothing changed."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            UPDATE reservations SET status = 'COMMITTED', updated_at = now()
            WHERE order_id = %s AND status = 'RESERVED'
            """,
            (order_id,),
        )
        return cur.rowcount == 1


async def release(pool: AsyncConnectionPool, order_id: uuid.UUID) -> bool:
    """Payment failed: return the stock (the saga's compensation). Returns False if nothing
    changed, for example for a duplicate event or an order that never reserved anything."""
    async with pool.connection() as conn, conn.transaction():
        # The status guard makes this happen at most once per order, however often the
        # PaymentFailed event is delivered.
        cur = await conn.execute(
            """
            UPDATE reservations SET status = 'RELEASED', updated_at = now()
            WHERE order_id = %s AND status = 'RESERVED'
            """,
            (order_id,),
        )
        if cur.rowcount == 0:
            return False
        # An atomic increment needs no version check, but it must still bump the version
        # so that a concurrent reservation which read the old row notices the change.
        await conn.execute(
            """
            UPDATE stock s SET available = s.available + ri.quantity, version = s.version + 1
            FROM reservation_items ri
            WHERE ri.order_id = %s AND s.sku = ri.sku
            """,
            (order_id,),
        )
        return True
