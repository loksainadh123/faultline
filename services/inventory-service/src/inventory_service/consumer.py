"""Consumes payment events and commits or releases the matching reservation.

Delivery is at-least-once: the offset is committed only after a message was handled, and
handling is idempotent (see reservations.commit / release), so a redelivery is harmless.
"""

import asyncio
import logging

from aiokafka import AIOKafkaConsumer, TopicPartition
from aiokafka.structs import ConsumerRecord
from psycopg_pool import AsyncConnectionPool

from inventory_service import reservations
from inventory_service.config import Settings
from inventory_service.events import InvalidEventError, parse_payment_event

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
    is retried until it succeeds: skipping a PaymentFailed would leak reserved stock."""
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
    outcome = parse_payment_event(value)
    context = {"order_id": str(outcome.order_id), "event_id": str(outcome.event_id)}
    if outcome.trace_id:
        context["trace_id"] = outcome.trace_id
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
