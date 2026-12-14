"""GET /metrics: what Prometheus scrapes and the alert rules query."""

import asyncio
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.parser import text_string_to_metric_families

from inventory_service.app import create_app
from inventory_service.config import Settings
from inventory_service.metrics import ContainerMemoryCollector

from .conftest import StockFactory


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(settings, consume=False)
    async with app.router.lifespan_context(app):
        yield app


async def scrape(app: FastAPI) -> str:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://inv") as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    return response.text


async def test_requests_are_timed_by_route_with_the_slo_bucket(
    app: FastAPI, new_sku: StockFactory
) -> None:
    labels = {"method": "POST", "uri": "/reservations", "status": "201", "outcome": "SUCCESS"}
    # Metrics are process-wide and other tests post reservations too: compare before/after.
    before = value(await scrape(app), "http_server_requests_seconds_count", **labels) or 0.0
    sku = await new_sku(5)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://inv") as client:
        await client.post(
            "/reservations",
            json={"order_id": str(uuid.uuid4()), "items": [{"sku": sku, "quantity": 1}]},
        )

    text = await scrape(app)

    assert value(text, "http_server_requests_seconds_count", **labels) == before + 1
    # The 300 ms bucket the p99 latency alert is computed from.
    assert value(text, "http_server_requests_seconds_bucket", **labels, le="0.3") is not None


async def test_unmatched_paths_share_one_series(app: FastAPI) -> None:
    # Scanners probe random paths; one series each would grow Prometheus without bound.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://inv") as client:
        await client.get(f"/probe-{uuid.uuid4()}")

    text = await scrape(app)

    labels = {"method": "GET", "uri": "UNKNOWN", "status": "404", "outcome": "CLIENT_ERROR"}
    assert value(text, "http_server_requests_seconds_count", **labels)
    assert "/probe-" not in text


async def test_the_pool_is_reported(app: FastAPI, settings: Settings) -> None:
    text = await scrape(app)

    assert value(text, "db_pool_connections_max") == settings.db_pool_max
    for name in ("active", "idle", "pending"):
        assert value(text, f"db_pool_connections_{name}") is not None


async def test_a_dead_consumer_reads_zero(app: FastAPI) -> None:
    assert value(await scrape(app), "consumer_running") == 1.0

    async def crash() -> None:
        raise RuntimeError("simulated crash")

    task = asyncio.create_task(crash())
    await asyncio.gather(task, return_exceptions=True)
    app.state.consumer_task = task

    assert value(await scrape(app), "consumer_running") == 0.0


def value(text: str, name: str, **labels: str) -> float | None:
    """The sample with exactly these labels; the exposition format doesn't fix label order."""
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name and sample.labels == labels:
                return sample.value
    return None


def scrape_collector(collector: ContainerMemoryCollector) -> str:
    registry = CollectorRegistry()
    registry.register(collector)
    return generate_latest(registry).decode()


def test_the_working_set_leaves_out_reclaimable_page_cache(tmp_path: Path) -> None:
    # Values read from the running inventory-service container.
    (tmp_path / "memory.current").write_text("94994432\n")
    (tmp_path / "memory.stat").write_text(
        "anon 55992320\nfile 38051840\nactive_file 0\ninactive_file 38055936\n"
    )
    (tmp_path / "memory.max").write_text("134217728\n")

    text = scrape_collector(ContainerMemoryCollector(tmp_path))

    assert value(text, "container_memory_working_set_bytes") == 94994432 - 38055936
    assert value(text, "container_memory_limit_bytes") == 134217728


def test_without_memory_stat_the_working_set_is_the_whole_usage(tmp_path: Path) -> None:
    (tmp_path / "memory.current").write_text("1000\n")

    text = scrape_collector(ContainerMemoryCollector(tmp_path))

    assert value(text, "container_memory_working_set_bytes") == 1000


def test_an_unlimited_container_reports_no_limit(tmp_path: Path) -> None:
    (tmp_path / "memory.current").write_text("1000\n")
    (tmp_path / "memory.max").write_text("max\n")

    text = scrape_collector(ContainerMemoryCollector(tmp_path))

    assert value(text, "container_memory_working_set_bytes") == 1000
    assert value(text, "container_memory_limit_bytes") is None


def test_outside_a_container_nothing_is_reported(tmp_path: Path) -> None:
    assert "container_memory" not in scrape_collector(ContainerMemoryCollector(tmp_path))


def test_every_consumer_series_exists_at_zero_from_the_start() -> None:
    # A fresh interpreter: this process's registry has seen other tests' messages.
    code = (
        "import inventory_service.consumer\n"
        "from prometheus_client import REGISTRY, generate_latest\n"
        "print(generate_latest(REGISTRY).decode())"
    )
    scraped = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    samples = {
        (s.name, tuple(sorted(s.labels.items()))): s.value
        for family in text_string_to_metric_families(scraped)
        for s in family.samples
    }
    for topic in ("payments.succeeded", "payments.failed"):
        assert samples[("consumer_message_handling_seconds_count", (("topic", topic),))] == 0
        for outcome in ("success", "invalid", "error"):
            key = ("consumer_messages_total", (("outcome", outcome), ("topic", topic)))
            assert samples[key] == 0
