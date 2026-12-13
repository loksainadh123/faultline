import random
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI

from payment_provider_sim.app import create_app
from payment_provider_sim.config import SimConfig

# No latency and no randomness unless a test asks for it.
QUIET = SimConfig(latency_ms=0, latency_jitter_ms=0, error_rate=0.0, decline_rate=0.0)

AppFactory = Callable[[SimConfig], FastAPI]


@pytest.fixture
def make_app() -> AppFactory:
    def factory(config: SimConfig = QUIET) -> FastAPI:
        return create_app(config, random.Random(42), log_json=False)

    return factory


@pytest.fixture
async def client(make_app: AppFactory) -> AsyncIterator[httpx.AsyncClient]:
    app = make_app(QUIET)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://sim"
    ) as c:
        c.app = app  # type: ignore[attr-defined]
        yield c


def charge_body(
    order_id: str = "0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b", amount: int = 5497
) -> dict[str, object]:
    return {"order_id": order_id, "amount_cents": amount, "currency": "USD"}
