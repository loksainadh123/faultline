"""Consumes payment events and commits or releases the matching reservation.

Delivery is at-least-once: the offset is committed only after a message was handled, and
handling is idempotent (see reservations.commit / release), so a redelivery is harmless.
"""

import asyncio
import logging
import time

from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.errors import CommitFailedError
from aiokafka.structs import ConsumerRecord
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import StatusCode
from psycopg_pool import AsyncConnectionPool

from inventory_service import reservations
from inventory_service.config import Settings
from inventory_service.events import InvalidEventError, parse_payment_event
from inventory_service.metrics import MESSAGE_SECONDS, MESSAGES
from inventory_service.telemetry import consumer_span

log = logging.getLogger(__name__)

TOPICS = ("payments.succeeded", "payments.failed")
OUTCOMES = ("success", "invalid", "error")


def _start_series_at_zero() -> None:
    """prometheus_client creates a labelled series on first use, and a series that first
    appears at 1 has no rate. Without this, after a restart or deploy the first message
    of each kind (the first failure, say) would be invisible to rate() and the alerts."""
    for topic in TOPICS:
        MESSAGE_SECONDS.labels(topic)
        for outcome in OUTCOMES:
            MESSAGES.labels(topic, outcome)


_start_series_at_zero()
_RETRY_INITIAL_S = 1.0
_RETRY_MAX_S = 30.0


def create_consumer(settings: Settings) -> AIOKafkaConsumer:
    return AIOKafkaConsumer(
        *TOPICS,
        bootstrap_servers=settings.kafka_bootstrap_servers,
        group_id=settings.kafka_group_id,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
    )


async def run(
    consumer: AIOKafkaConsumer, pool: AsyncConnectionPool, tracing: TracerProvider
) -> None:
    """Runs until cancelled. The consumer must already be started.

    If it ends any other way, the error is logged and the health endpoints report DOWN:
    a background task that dies quietly would leave a service that looks alive but
    processes nothing.
    """
    try:
        await _consume(consumer, pool, tracing)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.critical("payment event consumer crashed", exc_info=True)
        raise


async def _consume(
    consumer: AIOKafkaConsumer, pool: AsyncConnectionPool, tracing: TracerProvider
) -> None:
    async for record in consumer:
        # One span per message, continuing payment-service's trace; log lines and SQL queries
        # made while handling it belong to that trace.
        with consumer_span(tracing, record):
            start = time.perf_counter()
            await _handle_with_retry(record, pool)
            MESSAGE_SECONDS.labels(record.topic).observe(time.perf_counter() - start)
        try:
            await consumer.commit(
                {TopicPartition(record.topic, record.partition): record.offset + 1}
            )
        except CommitFailedError:
            # The group rebalanced while this message was handled: the consumer missed its
            # session timeout (a long stall, or the host slept). The message is redelivered to
            # whoever owns the partition now, this consumer included once it has rejoined, and
            # handling is idempotent. Crashing here would stop consumption for good (seen after
            # a laptop sleep during a fault-injection run).
            log.warning(
                "offset commit failed after a rebalance; the message will be redelivered",
                extra={
                    "topic": record.topic,
                    "partition": record.partition,
                    "offset": record.offset,
                },
            )


async def _handle_with_retry(record: ConsumerRecord, pool: AsyncConnectionPool) -> None:
    """A message that can't be parsed is skipped. Any other failure (the database is down)
    is retried until it succeeds: skipping a PaymentFailed would leak reserved stock."""
    delay = _RETRY_INITIAL_S
    attempt = 1
    span = trace.get_current_span()
    while True:
        try:
            await handle(record.value, pool)
            MESSAGES.labels(record.topic, "success").inc()
            return
        except InvalidEventError as e:
            MESSAGES.labels(record.topic, "invalid").inc()
            span.set_status(StatusCode.ERROR, "unreadable message skipped")
            log.error(
                "skipping unreadable message",
                extra=_coordinates(record) | {"error": str(e)},
            )
            return
        except Exception as e:
            MESSAGES.labels(record.topic, "error").inc()
            span.record_exception(e)
            log.warning(
                "processing failed, will retry",
                extra=_coordinates(record) | {"attempt": attempt, "error": repr(e)},
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, _RETRY_MAX_S)
            attempt += 1


async def handle(value: bytes | None, pool: AsyncConnectionPool) -> None:
    outcome = parse_payment_event(value)
    context = {"order_id": str(outcome.order_id), "event_id": str(outcome.event_id)}
    if outcome.succeeded:
        changed = await reservations.commit(pool, outcome.order_id)
        action = "committed"
    else:
        changed = await reservations.release(pool, outcome.order_id)
        action = "released"
    if changed:
        log.info(f"reservation {action}", extra=context)
    else:
        # Expected for redelivered events, and for orders that never reserved stock
        # (for example a payment that failed with OUT_OF_STOCK).
        log.info(f"no reserved reservation to mark {action}, ignoring", extra=context)


def _coordinates(record: ConsumerRecord) -> dict[str, object]:
    key = record.key.decode(errors="replace") if record.key is not None else None
    return {
        "topic": record.topic,
        "partition": record.partition,
        "offset": record.offset,
        "key": key,
    }
