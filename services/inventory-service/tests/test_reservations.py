import asyncio
import logging
import uuid

import pytest
from psycopg_pool import AsyncConnectionPool

from inventory_service import reservations
from inventory_service.reservations import ContentionError, Item, Outcome, UnknownSkuError

from .conftest import StockFactory, reservation_status, stock


async def test_reserving_takes_the_stock(pool: AsyncConnectionPool, new_sku: StockFactory) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()

    outcome = await reservations.reserve(pool, order_id, [Item(sku, 3)])

    assert outcome is Outcome.RESERVED
    assert await stock(pool, sku) == (7, 1)
    assert await reservation_status(pool, order_id) == "RESERVED"


async def test_reserving_again_for_the_same_order_changes_nothing(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, 3)])

    outcome = await reservations.reserve(pool, order_id, [Item(sku, 3)])

    assert outcome is Outcome.ALREADY_RESERVED
    assert await stock(pool, sku) == (7, 1)


async def test_one_short_item_reserves_nothing(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    plenty = await new_sku(10)
    scarce = await new_sku(1)
    order_id = uuid.uuid4()

    outcome = await reservations.reserve(pool, order_id, [Item(plenty, 2), Item(scarce, 2)])

    assert outcome is Outcome.OUT_OF_STOCK
    assert await stock(pool, plenty) == (10, 0)  # taken first, then rolled back
    assert await reservation_status(pool, order_id) is None


async def test_an_unknown_sku_reserves_nothing(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()

    with pytest.raises(UnknownSkuError):
        await reservations.reserve(pool, order_id, [Item(sku, 1), Item("NO-SUCH-SKU", 1)])

    assert await stock(pool, sku) == (10, 0)
    assert await reservation_status(pool, order_id) is None


async def test_ten_concurrent_orders_for_the_last_unit_exactly_one_wins(
    pool: AsyncConnectionPool, new_sku: StockFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="inventory_service.reservations")
    sku = await new_sku(1)

    outcomes = await asyncio.gather(
        *(reservations.reserve(pool, uuid.uuid4(), [Item(sku, 1)]) for _ in range(10))
    )

    assert outcomes.count(Outcome.RESERVED) == 1
    assert outcomes.count(Outcome.OUT_OF_STOCK) == 9
    assert await stock(pool, sku) == (0, 1)
    # Proof the requests really raced: without conflicts this test would pass even if the
    # version check were missing.
    conflicts = [r for r in caplog.records if r.getMessage().startswith("stock changed")]
    assert len(conflicts) > 0


async def test_under_heavy_contention_stock_is_never_oversold(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(100)
    orders = [uuid.uuid4() for _ in range(20)]

    results = await asyncio.gather(
        *(reservations.reserve(pool, o, [Item(sku, 3)]) for o in orders),
        return_exceptions=True,
    )

    reserved = sum(1 for r in results if r is Outcome.RESERVED)
    gave_up = sum(1 for r in results if isinstance(r, ContentionError))
    # Every request either reserved or gave up (and payment-service would retry it).
    assert reserved + gave_up == len(orders)
    available, version = await stock(pool, sku)
    assert available == 100 - 3 * reserved
    assert version == reserved


async def test_concurrent_requests_for_one_order_reserve_once(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()

    outcomes = await asyncio.gather(
        *(reservations.reserve(pool, order_id, [Item(sku, 2)]) for _ in range(5))
    )

    assert outcomes.count(Outcome.RESERVED) == 1
    assert outcomes.count(Outcome.ALREADY_RESERVED) == 4
    assert (await stock(pool, sku))[0] == 8


async def test_release_returns_the_stock_once(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, 4)])

    assert await reservations.release(pool, order_id) is True
    assert await reservations.release(pool, order_id) is False  # duplicate event

    assert await stock(pool, sku) == (10, 2)
    assert await reservation_status(pool, order_id) == "RELEASED"


async def test_a_released_order_is_not_reserved_again(
    pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, 4)])
    await reservations.release(pool, order_id)

    outcome = await reservations.reserve(pool, order_id, [Item(sku, 4)])

    assert outcome is Outcome.ALREADY_RELEASED
    assert (await stock(pool, sku))[0] == 10


async def test_commit_is_final(pool: AsyncConnectionPool, new_sku: StockFactory) -> None:
    sku = await new_sku(10)
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, 4)])

    assert await reservations.commit(pool, order_id) is True
    assert await reservations.commit(pool, order_id) is False
    # A stray PaymentFailed after the success must not return sold stock.
    assert await reservations.release(pool, order_id) is False

    assert (await stock(pool, sku))[0] == 6
    assert await reservation_status(pool, order_id) == "COMMITTED"


async def test_events_for_an_order_without_reservation_change_nothing(
    pool: AsyncConnectionPool,
) -> None:
    # For example PaymentFailed with OUT_OF_STOCK: nothing was ever reserved.
    order_id = uuid.uuid4()

    assert await reservations.release(pool, order_id) is False
    assert await reservations.commit(pool, order_id) is False
