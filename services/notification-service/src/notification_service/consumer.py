"""Consumes payment events and records one notification per event.

Delivery is at-least-once: the offset is committed only after a message was handled, and
handling is idempotent (see notifications.record), so a redelivery is harmless.
"""

import asyncio
import logging

from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.structs import ConsumerRecord
from psycopg_pool import AsyncConnectionPool

from notification_service import notifications
from notification_service.config import Settings
from notification_service.events import InvalidEventError, parse_payment_event

log = logging.getLogger(__name__)

TOPICS = ("payments.succeeded", "payments.failed")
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


async def run(consumer: AIOKafkaConsumer, pool: AsyncConnectionPool) -> None:
    """Runs until cancelled. The consumer must already be started.

    If it ends any other way, the error is logged and the health endpoints report DOWN:
    a background task that dies quietly would leave a service that looks alive but
    processes nothing.
    """
    try:
        await _consume(consumer, pool)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.critical("payment event consumer crashed", exc_info=True)
        raise


async def _consume(consumer: AIOKafkaConsumer, pool: AsyncConnectionPool) -> None:
    async for record in consumer:
        await _handle_with_retry(record, pool)
        await consumer.commit({TopicPartition(record.topic, record.partition): record.offset + 1})


async def _handle_with_retry(record: ConsumerRecord, pool: AsyncConnectionPool) -> None:
    """A message that can't be parsed is skipped. Any other failure (the database is down)
    is retried until it succeeds: skipping it would lose the customer's notification."""
    delay = _RETRY_INITIAL_S
    attempt = 1
    while True:
        try:
            await handle(record.value, pool)
            return
        except InvalidEventError as e:
            log.error(
                "skipping unreadable message",
                extra=_coordinates(record) | {"error": str(e)},
            )
            return
        except Exception as e:
            log.warning(
                "processing failed, will retry",
                extra=_coordinates(record) | {"attempt": attempt, "error": repr(e)},
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, _RETRY_MAX_S)
            attempt += 1


async def handle(value: bytes | None, pool: AsyncConnectionPool) -> None:
    result = parse_payment_event(value)
    context = {"order_id": str(result.order_id), "event_id": str(result.event_id)}
    if result.trace_id:
        context["trace_id"] = result.trace_id
    if await notifications.record(pool, result):
        log.info("notification sent", extra=context)
    else:
        log.info("event already notified, ignoring redelivery", extra=context)


def _coordinates(record: ConsumerRecord) -> dict[str, object]:
    key = record.key.decode(errors="replace") if record.key is not None else None
    return {
        "topic": record.topic,
        "partition": record.partition,
        "offset": record.offset,
        "key": key,
    }
