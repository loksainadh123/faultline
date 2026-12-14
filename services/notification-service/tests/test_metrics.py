"""GET /metrics: what Prometheus scrapes and the alert rules query."""

import asyncio
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from aiokafka import AIOKafkaProducer
from fastapi import FastAPI
from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.parser import text_string_to_metric_families
from psycopg_pool import AsyncConnectionPool

from notification_service.app import create_app
from notification_service.config import Settings
from notification_service.metrics import ContainerMemoryCollector

from .conftest import eventually, notifications_for, payment_event


@pytest.fixture(scope="module")
async def app(settings: Settings, kafka: str) -> AsyncIterator[FastAPI]:
    app = create_app(
        settings.model_copy(
            update={"kafka_bootstrap_servers": kafka, "kafka_group_id": f"test-{uuid.uuid4()}"}
        )
    )
    async with app.router.lifespan_context(app):
        yield app


async def scrape(app: FastAPI) -> str:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://notif") as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    return response.text


def value(text: str, name: str, **labels: str) -> float | None:
    """The sample with exactly these labels; the exposition format doesn't fix label order."""
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == name and sample.labels == labels:
                return sample.value
    return None


async def test_handled_messages_are_counted_by_outcome(
    app: FastAPI, pool: AsyncConnectionPool, producer: AIOKafkaProducer
) -> None:
    topic = "payments.failed"
    # Metrics are process-wide and the consumer may still be reading earlier tests' messages:
    # compare before/after, and wait for the counts rather than for one message.
    before = await scrape(app)
    success_before = value(before, "consumer_messages_total", topic=topic, outcome="success")
    invalid_before = value(before, "consumer_messages_total", topic=topic, outcome="invalid")
    order_id = uuid.uuid4()

    await producer.send_and_wait(topic, b"this is not json")
    await producer.send_and_wait(topic, payment_event("payment-failed", order_id))

    async def notified() -> bool:
        return len(await notifications_for(pool, order_id)) == 1

    await eventually("notification recorded", notified)
    after = await scrape(app)
    success = value(after, "consumer_messages_total", topic=topic, outcome="success")
    invalid = value(after, "consumer_messages_total", topic=topic, outcome="invalid")
    assert success is not None and success >= (success_before or 0) + 1
    assert invalid is not None and invalid >= (invalid_before or 0) + 1
    handled = value(after, "consumer_message_handling_seconds_count", topic=topic)
    assert handled is not None and handled >= 2


async def test_the_pool_is_reported(app: FastAPI, settings: Settings) -> None:
    text = await scrape(app)

    assert value(text, "db_pool_connections_max") == settings.db_pool_max
    for name in ("active", "idle", "pending"):
        assert value(text, f"db_pool_connections_{name}") is not None


async def test_a_dead_consumer_reads_zero(app: FastAPI) -> None:
    assert value(await scrape(app), "consumer_running") == 1.0
    running = app.state.consumer_task

    async def crash() -> None:
        raise RuntimeError("simulated crash")

    task = asyncio.create_task(crash())
    await asyncio.gather(task, return_exceptions=True)
    app.state.consumer_task = task
    try:
        assert value(await scrape(app), "consumer_running") == 0.0
    finally:
        # The lifespan cancels the real task on shutdown, not whatever is in app.state.
        app.state.consumer_task = running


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
        "import notification_service.consumer\n"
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
