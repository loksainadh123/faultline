"""The planted faults behind feature flags (see stock_checks): off, nothing happens."""

import json
import logging
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from inventory_service import stock_checks
from inventory_service.app import create_app
from inventory_service.config import Settings
from inventory_service.flags import FeatureFlags

from .conftest import StockFactory


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(stock_checks, "_cache", [])
    yield


def flags(tmp_path: Path, **values: object) -> FeatureFlags:
    path = tmp_path / "flags.json"
    path.write_text(json.dumps(values))
    return FeatureFlags(path)


async def test_with_every_flag_off_nothing_happens(
    tmp_path: Path, pool: AsyncConnectionPool, caplog: pytest.LogCaptureFixture
) -> None:
    start = time.perf_counter()
    await stock_checks.before_reservation(flags(tmp_path), pool, ["SKU-0001"])
    assert time.perf_counter() - start < 0.05
    assert stock_checks._cache == []
    assert not stock_checks._audits
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_the_cache_keeps_every_reservation(tmp_path: Path, pool: AsyncConnectionPool) -> None:
    leaky = flags(tmp_path, reservation_cache_kb=4)
    for _ in range(3):
        await stock_checks.before_reservation(leaky, pool, ["SKU-0001"])
    assert [len(entry) for entry in stock_checks._cache] == [4096] * 3


async def test_price_recalculation_holds_the_event_loop(
    tmp_path: Path, pool: AsyncConnectionPool
) -> None:
    start = time.perf_counter()
    await stock_checks.before_reservation(flags(tmp_path, price_recalc_ms=60), pool, ["S"])
    assert time.perf_counter() - start >= 0.06


async def test_an_audit_holds_a_pooled_connection_in_the_background(
    tmp_path: Path, pool: AsyncConnectionPool
) -> None:
    start = time.perf_counter()
    await stock_checks.before_reservation(flags(tmp_path, stock_audit_s=1), pool, ["S"])
    assert time.perf_counter() - start < 0.5  # not awaited by the handler
    [audit] = stock_checks._audits
    await audit
    assert time.perf_counter() - start >= 1.0
    assert not stock_checks._audits


async def test_verbose_warnings_are_several_per_item(
    tmp_path: Path, pool: AsyncConnectionPool, caplog: pytest.LogCaptureFixture
) -> None:
    noisy = flags(tmp_path, verbose_stock_warnings=True)
    await stock_checks.before_reservation(noisy, pool, ["SKU-0001", "SKU-0002"])
    warnings = [r for r in caplog.records if r.name == "inventory_service.stock"]
    assert len(warnings) == 8
    assert all(r.levelno == logging.WARNING for r in warnings)


async def test_the_reservation_handler_runs_the_checks(
    settings: Settings, tmp_path: Path, new_sku: StockFactory
) -> None:
    (tmp_path / "flags.json").write_text('{"slow_reservations_ms": 300}')
    app = create_app(
        settings.model_copy(update={"flags_file": str(tmp_path / "flags.json")}), consume=False
    )
    sku = await new_sku(5)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://inv") as c,
    ):
        start = time.perf_counter()
        body = {"order_id": str(uuid.uuid4()), "items": [{"sku": sku, "quantity": 1}]}
        response = await c.post("/reservations", json=body)
    assert response.status_code == 201
    assert time.perf_counter() - start >= 0.3
