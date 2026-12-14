"""The whole path through Kafka: a payment event commits or releases the reservation."""

import uuid
from collections.abc import AsyncIterator

import psycopg
import pytest
from aiokafka import AIOKafkaProducer, TopicPartition
from aiokafka.errors import CommitFailedError
from aiokafka.structs import ConsumerRecord
from opentelemetry.sdk.trace import TracerProvider
from psycopg_pool import AsyncConnectionPool

from inventory_service import consumer, reservations
from inventory_service.app import create_app
from inventory_service.config import Settings
from inventory_service.reservations import Item

from .conftest import StockFactory, eventually, payment_event, reservation_status, stock


@pytest.fixture(scope="module")
async def running_app(settings: Settings, kafka: str) -> AsyncIterator[None]:
    app = create_app(
        settings.model_copy(
            update={"kafka_bootstrap_servers": kafka, "kafka_group_id": f"test-{uuid.uuid4()}"}
        )
    )
    async with app.router.lifespan_context(app):
        yield


async def reserved_order(pool: AsyncConnectionPool, sku: str, quantity: int) -> uuid.UUID:
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, quantity)])
    return order_id


async def send(producer: AIOKafkaProducer, topic: str, order_id: uuid.UUID, value: bytes) -> None:
    # Partition 0 for everything, so messages are handled in the order they were sent.
    await producer.send_and_wait(topic, value, key=str(order_id).encode(), partition=0)


@pytest.mark.usefixtures("running_app")
async def test_payment_failed_releases_the_stock_once(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = await reserved_order(pool, sku, 4)
    marker = await reserved_order(pool, sku, 1)

    event = payment_event("payment-failed", order_id)
    await send(producer, "payments.failed", order_id, event)
    await send(producer, "payments.failed", order_id, event)  # redelivery
    await send(producer, "payments.failed", marker, payment_event("payment-failed", marker))

    async def marker_released() -> bool:
        return await reservation_status(pool, marker) == "RELEASED"

    await eventually("marker released", marker_released)
    assert await reservation_status(pool, order_id) == "RELEASED"
    assert (await stock(pool, sku))[0] == 10  # 4 and 1 returned, the duplicate ignored


@pytest.mark.usefixtures("running_app")
async def test_payment_succeeded_commits_the_reservation(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = await reserved_order(pool, sku, 4)

    await send(
        producer, "payments.succeeded", order_id, payment_event("payment-succeeded", order_id)
    )

    async def committed() -> bool:
        return await reservation_status(pool, order_id) == "COMMITTED"

    await eventually("reservation committed", committed)
    assert (await stock(pool, sku))[0] == 6


@pytest.mark.usefixtures("running_app")
async def test_an_unreadable_message_is_skipped(
    pool: AsyncConnectionPool, producer: AIOKafkaProducer, new_sku: StockFactory
) -> None:
    sku = await new_sku(10)
    order_id = await reserved_order(pool, sku, 2)

    await send(producer, "payments.failed", order_id, b"this is not json")
    await send(producer, "payments.failed", order_id, payment_event("payment-failed", order_id))

    async def released() -> bool:
        return await reservation_status(pool, order_id) == "RELEASED"

    # The bad message didn't block the partition.
    await eventually("valid event after the bad one handled", released)


@pytest.mark.usefixtures("running_app")
@pytest.mark.parametrize("codec", ["snappy", "lz4", "zstd"])
async def test_a_compressed_batch_is_read(
    pool: AsyncConnectionPool, kafka: str, new_sku: StockFactory, codec: str
) -> None:
    # Compression is the producer's choice (rpk compresses with snappy by default); a
    # consumer that can't decompress a batch can't get past it at all.
    sku = await new_sku(10)
    order_id = await reserved_order(pool, sku, 2)
    compressing = AIOKafkaProducer(bootstrap_servers=kafka, compression_type=codec)
    await compressing.start()
    try:
        await send(
            compressing, "payments.failed", order_id, payment_event("payment-failed", order_id)
        )
    finally:
        await compressing.stop()

    async def released() -> bool:
        return await reservation_status(pool, order_id) == "RELEASED"

    await eventually(f"{codec} batch handled", released)


async def test_a_transient_failure_is_retried_not_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Skipping a PaymentFailed because the database was briefly down would leak stock.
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
    monkeypatch: pytest.MonkeyPatch,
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

    await consumer._consume(fake, pool=None, tracing=TracerProvider())  # type: ignore[arg-type]

    assert handled == [b"first", b"second"]
    assert fake.committed == [-1, 2]
