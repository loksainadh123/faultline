"""The whole path through Kafka: a payment event becomes exactly one notification."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import psycopg
import pytest
from aiokafka import AIOKafkaProducer, TopicPartition
from aiokafka.errors import CommitFailedError
from aiokafka.structs import ConsumerRecord
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from psycopg_pool import AsyncConnectionPool

from notification_service import consumer
from notification_service.app import create_app
from notification_service.config import Settings
from notification_service.flags import FeatureFlags

from .conftest import eventually, notifications_for, payment_event


@pytest.fixture(scope="module")
async def running_app(settings: Settings, kafka: str) -> AsyncIterator[FastAPI]:
    app = create_app(
        settings.model_copy(
            update={"kafka_bootstrap_servers": kafka, "kafka_group_id": f"test-{uuid.uuid4()}"}
        )
    )
    async with app.router.lifespan_context(app):
        yield app


async def send(producer: AIOKafkaProducer, topic: str, order_id: uuid.UUID, value: bytes) -> None:
    # Partition 0 for everything, so messages are handled in the order they were sent.
    await producer.send_and_wait(topic, value, key=str(order_id).encode(), partition=0)


@pytest.mark.usefixtures("running_app")
async def test_a_redelivered_event_notifies_once(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer
) -> None:
    order_id = uuid.uuid4()
    marker = uuid.uuid4()
    event = payment_event("payment-succeeded", order_id)

    await send(producer, "payments.succeeded", order_id, event)
    await send(producer, "payments.succeeded", order_id, event)  # same event_id again
    await send(producer, "payments.succeeded", marker, payment_event("payment-succeeded", marker))

    async def marker_notified() -> bool:
        return len(await notifications_for(pool, marker)) == 1

    await eventually("marker notified", marker_notified)
    assert await notifications_for(pool, order_id) == [
        f"Payment of 54.97 USD received for order {order_id}."
    ]


@pytest.mark.usefixtures("running_app")
async def test_a_failed_payment_notifies_with_the_reason(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer
) -> None:
    order_id = uuid.uuid4()

    await send(producer, "payments.failed", order_id, payment_event("payment-failed", order_id))

    async def notified() -> bool:
        return len(await notifications_for(pool, order_id)) == 1

    await eventually("failure notified", notified)
    (message,) = await notifications_for(pool, order_id)
    assert message.startswith("Payment of 54.97 USD for order")
    assert message.endswith("failed (OUT_OF_STOCK).")


@pytest.mark.usefixtures("running_app")
async def test_an_unreadable_message_is_skipped(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer
) -> None:
    order_id = uuid.uuid4()

    await send(producer, "payments.failed", order_id, b"this is not json")
    await send(producer, "payments.failed", order_id, payment_event("payment-failed", order_id))

    async def notified() -> bool:
        return len(await notifications_for(pool, order_id)) == 1

    # The bad message didn't block the partition.
    await eventually("valid event after the bad one handled", notified)


@pytest.mark.usefixtures("running_app")
@pytest.mark.parametrize("codec", ["snappy", "lz4", "zstd"])
async def test_a_compressed_batch_is_read(
    pool: AsyncConnectionPool, kafka: str, codec: str
) -> None:
    # Compression is the producer's choice (rpk compresses with snappy by default); a
    # consumer that can't decompress a batch can't get past it at all.
    order_id = uuid.uuid4()
    compressing = AIOKafkaProducer(bootstrap_servers=kafka, compression_type=codec)
    await compressing.start()
    try:
        await send(
            compressing, "payments.failed", order_id, payment_event("payment-failed", order_id)
        )
    finally:
        await compressing.stop()

    async def notified() -> bool:
        return len(await notifications_for(pool, order_id)) == 1

    await eventually(f"{codec} batch handled", notified)


async def test_health(running_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=running_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://n") as client:
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/health/ready")).json() == {"status": "UP"}


async def test_a_dead_consumer_fails_both_health_checks(running_app: FastAPI) -> None:
    async def crash() -> None:
        raise RuntimeError("simulated consumer crash")

    real_task = running_app.state.consumer_task
    running_app.state.consumer_task = asyncio.create_task(crash())
    with contextlib.suppress(RuntimeError):
        await running_app.state.consumer_task
    try:
        transport = httpx.ASGITransport(app=running_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://n") as client:
            assert (await client.get("/health/live")).status_code == 503
            assert (await client.get("/health/ready")).status_code == 503
    finally:
        running_app.state.consumer_task = real_task


async def test_a_transient_failure_is_retried_not_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bytes | None] = []

    async def flaky_handle(value: bytes | None, pool: object) -> None:
        calls.append(value)
        if len(calls) < 3:
            raise psycopg.OperationalError("simulated outage")

    monkeypatch.setattr(consumer, "handle", flaky_handle)
    monkeypatch.setattr(consumer, "_RETRY_INITIAL_S", 0.01)
    record = ConsumerRecord(
        topic="payments.failed",
        partition=0,
        offset=7,
        timestamp=0,
        timestamp_type=0,
        key=None,
        value=b"{}",
        checksum=None,
        serialized_key_size=0,
        serialized_value_size=2,
        headers=(),
    )

    await consumer._handle_with_retry(record, pool=None)  # type: ignore[arg-type]

    assert calls == [b"{}", b"{}", b"{}"]


class _FakeConsumer:
    """Yields the given messages; with lose_first_commit, committing the first one fails as it
    does after a rebalance."""

    def __init__(self, records: list[ConsumerRecord], *, lose_first_commit: bool) -> None:
        self.records = records
        self.lose_first_commit = lose_first_commit
        self.committed: list[int] = []

    def __aiter__(self) -> AsyncIterator[ConsumerRecord]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[ConsumerRecord]:
        for record in self.records:
            yield record

    async def commit(self, offsets: dict[TopicPartition, int]) -> None:
        [offset] = offsets.values()
        if self.lose_first_commit and not self.committed:
            self.committed.append(-1)
            raise CommitFailedError("group rebalanced")
        self.committed.append(offset)


async def test_a_commit_lost_to_a_rebalance_does_not_stop_the_consumer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handled: list[bytes | None] = []

    async def handle(value: bytes | None, pool: object) -> None:
        handled.append(value)

    monkeypatch.setattr(consumer, "handle", handle)
    records = [
        ConsumerRecord(
            topic="payments.failed",
            partition=0,
            offset=offset,
            timestamp=0,
            timestamp_type=0,
            key=None,
            value=value,
            checksum=None,
            serialized_key_size=0,
            serialized_value_size=len(value),
            headers=(),
        )
        for offset, value in [(0, b"first"), (1, b"second")]
    ]
    fake = _FakeConsumer(records, lose_first_commit=True)

    no_flags = FeatureFlags(tmp_path / "absent.json")
    await consumer._consume(fake, pool=None, tracing=TracerProvider(), flags=no_flags)  # type: ignore[arg-type]

    assert handled == [b"first", b"second"]
    assert fake.committed == [-1, 2]


async def test_digest_batching_stalls_the_consumer_until_it_is_turned_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handled: list[bytes | None] = []

    async def handle(value: bytes | None, pool: object) -> None:
        handled.append(value)

    monkeypatch.setattr(consumer, "handle", handle)
    path = tmp_path / "flags.json"
    path.write_text('{"digest_batching": true}')
    flags = FeatureFlags(path)
    record = ConsumerRecord(
        topic="payments.failed",
        partition=0,
        offset=0,
        timestamp=0,
        timestamp_type=0,
        key=None,
        value=b"held",
        checksum=None,
        serialized_key_size=0,
        serialized_value_size=4,
        headers=(),
    )
    fake = _FakeConsumer([record], lose_first_commit=False)

    task = asyncio.create_task(
        consumer._consume(fake, pool=None, tracing=TracerProvider(), flags=flags)  # type: ignore[arg-type]
    )
    await asyncio.sleep(1.5)
    assert handled == []  # stalled, not crashed
    assert not task.done()

    path.unlink()
    flags.reload()
    await asyncio.wait_for(task, timeout=3)
    assert handled == [b"held"]
