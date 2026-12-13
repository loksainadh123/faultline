import asyncio
import time

import httpx

from payment_provider_sim.config import SimConfig

from .conftest import QUIET, AppFactory, charge_body


def key(name: str) -> dict[str, str]:
    return {"Idempotency-Key": name}


async def test_successful_charge(client: httpx.AsyncClient) -> None:
    response = await client.post("/charges", json=charge_body(), headers=key("k1"))

    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    assert response.json()["charge_id"].startswith("ch_")


async def test_same_key_and_body_replays_without_charging_again(client: httpx.AsyncClient) -> None:
    first = await client.post("/charges", json=charge_body(), headers=key("k1"))
    second = await client.post("/charges", json=charge_body(), headers=key("k1"))

    assert second.status_code == 200
    assert second.json()["charge_id"] == first.json()["charge_id"]
    assert second.headers["Idempotent-Replayed"] == "true"
    assert client.app.state.ledger.charges_made == 1  # type: ignore[attr-defined]


async def test_same_key_with_different_body_is_rejected(client: httpx.AsyncClient) -> None:
    await client.post("/charges", json=charge_body(amount=100), headers=key("k1"))

    response = await client.post("/charges", json=charge_body(amount=999), headers=key("k1"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "idempotency_key_reused"


async def test_missing_idempotency_key_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post("/charges", json=charge_body())

    assert response.status_code == 400


async def test_invalid_body_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/charges", json={**charge_body(), "amount_cents": -5}, headers=key("k1")
    )

    assert response.status_code == 422


async def test_transient_error_is_not_remembered(make_app: AppFactory) -> None:
    app = make_app(QUIET.model_copy(update={"error_rate": 1.0}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://s") as c:
        failed = await c.post("/charges", json=charge_body(), headers=key("k1"))
        await c.put("/config", json=QUIET.model_dump())
        retried = await c.post("/charges", json=charge_body(), headers=key("k1"))

    assert failed.status_code == 503
    # The retry with the same key is executed, not replayed: the 503 was not stored.
    assert retried.status_code == 200
    assert "Idempotent-Replayed" not in retried.headers


async def test_decline_is_final_and_replayed(make_app: AppFactory) -> None:
    app = make_app(QUIET.model_copy(update={"decline_rate": 1.0}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://s") as c:
        first = await c.post("/charges", json=charge_body(), headers=key("k1"))
        await c.put("/config", json=QUIET.model_dump())
        second = await c.post("/charges", json=charge_body(), headers=key("k1"))

    assert first.status_code == 402
    assert second.status_code == 402
    assert second.headers["Idempotent-Replayed"] == "true"
    assert app.state.ledger.charges_made == 0


async def test_concurrent_requests_with_one_key_charge_once(make_app: AppFactory) -> None:
    app = make_app(QUIET.model_copy(update={"latency_ms": 100}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://s") as c:
        responses = await asyncio.gather(
            c.post("/charges", json=charge_body(), headers=key("k1")),
            c.post("/charges", json=charge_body(), headers=key("k1")),
        )

    assert sorted(r.status_code for r in responses) == [200, 409]
    assert app.state.ledger.charges_made == 1


async def test_latency_is_applied(make_app: AppFactory) -> None:
    app = make_app(QUIET.model_copy(update={"latency_ms": 150}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://s") as c:
        started = time.monotonic()
        await c.post("/charges", json=charge_body(), headers=key("k1"))

    assert time.monotonic() - started >= 0.15


async def test_config_can_be_read_and_changed(client: httpx.AsyncClient) -> None:
    new = SimConfig(latency_ms=500, latency_jitter_ms=0, error_rate=0.5, decline_rate=0.1)

    put = await client.put("/config", json=new.model_dump())
    got = await client.get("/config")

    assert put.status_code == 200
    assert got.json() == new.model_dump()


async def test_invalid_config_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.put("/config", json={**QUIET.model_dump(), "error_rate": 1.5})

    assert response.status_code == 422


async def test_health(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health/live")).json() == {"status": "UP"}
    assert (await client.get("/health/ready")).json() == {"status": "UP"}
