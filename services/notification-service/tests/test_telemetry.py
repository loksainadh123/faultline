"""Traces: one trace runs from payment-service's Kafka record through every SQL query here."""

import logging
import uuid
from collections.abc import AsyncIterator

import pytest
from aiokafka import AIOKafkaProducer
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision
from opentelemetry.trace import SpanKind
from psycopg_pool import AsyncConnectionPool

from notification_service.app import create_app
from notification_service.config import Settings
from notification_service.logging_setup import JsonFormatter
from notification_service.telemetry import DropRootClientSpans

from .conftest import eventually, notifications_for, payment_event

PARENT_SPAN_ID = "00f067aa0ba902b7"


@pytest.fixture(scope="module")
async def exported(settings: Settings, kafka: str) -> AsyncIterator[InMemorySpanExporter]:
    app = create_app(
        settings.model_copy(
            update={"kafka_bootstrap_servers": kafka, "kafka_group_id": f"test-{uuid.uuid4()}"}
        )
    )
    spans = InMemorySpanExporter()
    provider: TracerProvider = app.state.tracer_provider
    provider.add_span_processor(SimpleSpanProcessor(spans))
    async with app.router.lifespan_context(app):
        yield spans


def in_trace(spans: InMemorySpanExporter, trace_id: str) -> list[ReadableSpan]:
    return [
        s
        for s in spans.get_finished_spans()
        if s.context is not None and trace.format_trace_id(s.context.trace_id) == trace_id
    ]


def parent_id(span: ReadableSpan) -> str | None:
    return None if span.parent is None else trace.format_span_id(span.parent.span_id)


def span_id(span: ReadableSpan) -> str:
    assert span.context is not None
    return trace.format_span_id(span.context.span_id)


def traceparent(trace_id: str) -> list[tuple[str, bytes]]:
    return [("traceparent", f"00-{trace_id}-{PARENT_SPAN_ID}-01".encode())]


async def test_a_kafka_message_continues_the_producers_trace(
    exported: InMemorySpanExporter, pool: AsyncConnectionPool, producer: AIOKafkaProducer
) -> None:
    order_id = uuid.uuid4()
    trace_id = uuid.uuid4().hex  # this test's own, so earlier messages don't match

    await producer.send_and_wait(
        "payments.succeeded",
        payment_event("payment-succeeded", order_id),
        key=str(order_id).encode(),
        headers=traceparent(trace_id),
    )

    async def notified() -> bool:
        return len(await notifications_for(pool, order_id)) == 1

    await eventually("notification recorded", notified)

    async def consumer_span_ended() -> bool:
        return any(s.kind == SpanKind.CONSUMER for s in in_trace(exported, trace_id))

    # The span ends just after the row is written; wait for it rather than race it.
    await eventually("consumer span ended", consumer_span_ended)
    ours = in_trace(exported, trace_id)
    [consumer] = [s for s in ours if s.kind == SpanKind.CONSUMER]
    assert consumer.name == "payments.succeeded process"
    assert parent_id(consumer) == PARENT_SPAN_ID
    queries = [s for s in ours if s.kind == SpanKind.CLIENT]
    assert queries, "SQL queries should be spans in the message's trace"
    assert all(parent_id(q) == span_id(consumer) for q in queries)


async def test_an_unreadable_message_marks_its_span_as_an_error(
    exported: InMemorySpanExporter, producer: AIOKafkaProducer
) -> None:
    trace_id = uuid.uuid4().hex

    await producer.send_and_wait(
        "payments.failed", b"this is not json", headers=traceparent(trace_id)
    )

    async def span_ended() -> bool:
        return bool(in_trace(exported, trace_id))

    await eventually("consumer span ended", span_ended)
    [span] = in_trace(exported, trace_id)
    assert span.status.status_code == trace.StatusCode.ERROR


def test_the_sampler_drops_only_parentless_client_spans() -> None:
    sampler = DropRootClientSpans()

    def decision(kind: SpanKind) -> bool:
        result = sampler.should_sample(None, 1, "x", kind=kind)
        return result.decision == Decision.RECORD_AND_SAMPLE

    assert not decision(SpanKind.CLIENT)
    assert decision(SpanKind.CONSUMER)


def test_log_lines_carry_the_current_trace_and_span() -> None:
    provider = TracerProvider()
    record = logging.makeLogRecord({"msg": "hello", "levelname": "INFO"})

    with provider.get_tracer("test").start_as_current_span("work") as span:
        inside = JsonFormatter().format(record)
    outside = JsonFormatter().format(record)

    context = span.get_span_context()
    assert f'"trace_id": "{trace.format_trace_id(context.trace_id)}"' in inside
    assert f'"span_id": "{trace.format_span_id(context.span_id)}"' in inside
    assert "trace_id" not in outside
