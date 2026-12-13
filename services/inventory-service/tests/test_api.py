import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from inventory_service import reservations
from inventory_service.app import create_app
from inventory_service.config import Settings

from .conftest import StockFactory


@pytest.fixture(scope="module")
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, consume=False)
    # httpx's ASGI transport doesn't run the lifespan, so run it here (pool, schema).
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://inv") as c,
    ):
        yield c


def body(order_id: uuid.UUID, *items: tuple[str, int]) -> dict[str, object]:
    return {
        "order_id": str(order_id),
        "items": [{"sku": sku, "quantity": qty} for sku, qty in items],
    }


async def test_a_new_reservation_is_201_and_a_repeat_is_200(
    client: httpx.AsyncClient, new_sku: StockFactory
) -> None:
    sku = await new_sku(5)
    order_id = uuid.uuid4()

    first = await client.post("/reservations", json=body(order_id, (sku, 2)))
    again = await client.post("/reservations", json=body(order_id, (sku, 2)))

    assert first.status_code == 201
    assert first.json() == {"order_id": str(order_id), "status": "RESERVED"}
    assert again.status_code == 200
    assert again.json()["status"] == "ALREADY_RESERVED"


async def test_out_of_stock_is_409(client: httpx.AsyncClient, new_sku: StockFactory) -> None:
    sku = await new_sku(1)

    response = await client.post("/reservations", json=body(uuid.uuid4(), (sku, 2)))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "out_of_stock"


async def test_a_released_order_is_409(
    client: httpx.AsyncClient, pool: AsyncConnectionPool, new_sku: StockFactory
) -> None:
    sku = await new_sku(5)
    order_id = uuid.uuid4()
    await client.post("/reservations", json=body(order_id, (sku, 1)))
    await reservations.release(pool, order_id)

    response = await client.post("/reservations", json=body(order_id, (sku, 1)))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "reservation_released"


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"sku": "SKU-0001", "quantity": 0}],
        [{"sku": "SKU-0001", "quantity": 101}],
        [{"sku": "lowercase", "quantity": 1}],
        [{"sku": "SKU-0001", "quantity": 1}, {"sku": "SKU-0001", "quantity": 1}],
    ],
)
async def test_an_invalid_request_is_422(
    client: httpx.AsyncClient, items: list[dict[str, object]]
) -> None:
    response = await client.post(
        "/reservations", json={"order_id": str(uuid.uuid4()), "items": items}
    )

    assert response.status_code == 422


async def test_an_unknown_sku_is_422(client: httpx.AsyncClient) -> None:
    response = await client.post("/reservations", json=body(uuid.uuid4(), ("NO-SUCH-SKU", 1)))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_sku"


async def test_giving_up_under_contention_is_503(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def always_contended(*args: object) -> reservations.Outcome:
        raise reservations.ContentionError("simulated")

    monkeypatch.setattr(reservations, "reserve", always_contended)

    response = await client.post("/reservations", json=body(uuid.uuid4(), ("SKU-0001", 1)))

    assert response.status_code == 503


async def test_health(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health/live")).status_code == 200
    assert (await client.get("/health/ready")).json() == {"status": "UP"}


async def test_a_dead_consumer_fails_both_health_checks(settings: Settings) -> None:
    app = create_app(settings, consume=False)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://inv") as c,
    ):

        async def crash() -> None:
            raise RuntimeError("simulated consumer crash")

        app.state.consumer_task = asyncio.create_task(crash())
        await asyncio.sleep(0)  # let it run and fail
        with contextlib.suppress(RuntimeError):
            await app.state.consumer_task

        assert (await c.get("/health/live")).status_code == 503
        assert (await c.get("/health/ready")).status_code == 503
