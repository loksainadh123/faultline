"""Traces: one trace runs from the caller (HTTP or Kafka) through every SQL query here."""

import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from aiokafka import AIOKafkaProducer
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision
from opentelemetry.trace import SpanKind
from psycopg_pool import AsyncConnectionPool

from inventory_service import reservations
from inventory_service.app import create_app
from inventory_service.config import Settings
from inventory_service.logging_setup import JsonFormatter
from inventory_service.reservations import Item
from inventory_service.telemetry import DropRootClientSpans

from .conftest import StockFactory, eventually, payment_event, reservation_status

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT_SPAN_ID = "00f067aa0ba902b7"
TRACEPARENT = f"00-{TRACE_ID}-{PARENT_SPAN_ID}-01"


@dataclass
class Traced:
    app: FastAPI
    client: httpx.AsyncClient
    spans: InMemorySpanExporter


@pytest.fixture(scope="module")
async def traced(settings: Settings, kafka: str) -> AsyncIterator[Traced]:
    app = create_app(
        settings.model_copy(
            update={"kafka_bootstrap_servers": kafka, "kafka_group_id": f"test-{uuid.uuid4()}"}
        )
    )
    spans = InMemorySpanExporter()
    provider: TracerProvider = app.state.tracer_provider
    provider.add_span_processor(SimpleSpanProcessor(spans))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://inv") as c,
    ):
        yield Traced(app, c, spans)


@pytest.fixture
def spans(traced: Traced) -> InMemorySpanExporter:
    traced.spans.clear()
    return traced.spans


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


async def test_an_http_request_continues_the_callers_trace_into_its_queries(
    traced: Traced, spans: InMemorySpanExporter, new_sku: StockFactory
) -> None:
    sku = await new_sku(5)

    response = await traced.client.post(
        "/reservations",
        json={"order_id": str(uuid.uuid4()), "items": [{"sku": sku, "quantity": 1}]},
        headers={"traceparent": TRACEPARENT},
    )

    assert response.status_code == 201
    ours = in_trace(spans, TRACE_ID)
    server = [s for s in ours if s.kind == SpanKind.SERVER]
    assert len(server) == 1
    assert parent_id(server[0]) == PARENT_SPAN_ID
    queries = [s for s in ours if s.kind == SpanKind.CLIENT]
    assert queries, "SQL queries should be spans in the request's trace"
    assert all(parent_id(q) == span_id(server[0]) for q in queries)
    # Only the request and its queries: no ASGI send/receive spans.
    assert {s.kind for s in ours} == {SpanKind.SERVER, SpanKind.CLIENT}


async def test_health_checks_make_no_traces(traced: Traced, spans: InMemorySpanExporter) -> None:
    # /health/ready runs SELECT 1: the route is excluded and the parentless query dropped.
    # The consumer may be handling earlier tests' messages meanwhile; those spans are fine.
    response = await traced.client.get("/health/ready")

    assert response.status_code == 200
    unwanted = [
        s
        for s in spans.get_finished_spans()
        if s.kind == SpanKind.SERVER or (s.kind == SpanKind.CLIENT and s.parent is None)
    ]
    assert unwanted == []


async def test_a_kafka_message_continues_the_producers_trace(
    traced: Traced,
    spans: InMemorySpanExporter,
    pool: AsyncConnectionPool,
    producer: AIOKafkaProducer,
    new_sku: StockFactory,
) -> None:
    sku = await new_sku(5)
    order_id = uuid.uuid4()
    await reservations.reserve(pool, order_id, [Item(sku, 1)])
    trace_id = uuid.uuid4().hex  # this test's own, so earlier messages don't match

    await producer.send_and_wait(
        "payments.failed",
        payment_event("payment-failed", order_id),
        key=str(order_id).encode(),
        headers=[("traceparent", f"00-{trace_id}-{PARENT_SPAN_ID}-01".encode())],
    )

    async def released() -> bool:
        return await reservation_status(pool, order_id) == "RELEASED"

    await eventually("reservation released", released)

    async def consumer_span_ended() -> bool:
        return any(s.kind == SpanKind.CONSUMER for s in in_trace(spans, trace_id))

    # The span ends just after the row is written; wait for it rather than race it.
    await eventually("consumer span ended", consumer_span_ended)
    ours = in_trace(spans, trace_id)
    consumer = [s for s in ours if s.kind == SpanKind.CONSUMER]
    assert len(consumer) == 1
    assert consumer[0].name == "payments.failed process"
    assert parent_id(consumer[0]) == PARENT_SPAN_ID
    assert consumer[0].attributes is not None
    assert consumer[0].attributes["messaging.kafka.message.key"] == str(order_id)
    queries = [s for s in ours if s.kind == SpanKind.CLIENT]
    assert queries
    assert all(parent_id(q) == span_id(consumer[0]) for q in queries)


async def test_an_unreadable_message_marks_its_span_as_an_error(
    traced: Traced, spans: InMemorySpanExporter, producer: AIOKafkaProducer
) -> None:
    trace_id = uuid.uuid4().hex

    await producer.send_and_wait(
        "payments.failed",
        b"this is not json",
        headers=[("traceparent", f"00-{trace_id}-{PARENT_SPAN_ID}-01".encode())],
    )

    async def span_ended() -> bool:
        return bool(in_trace(spans, trace_id))

    await eventually("consumer span ended", span_ended)
    [span] = in_trace(spans, trace_id)
    assert span.status.status_code == trace.StatusCode.ERROR


def test_the_sampler_drops_only_parentless_client_spans() -> None:
    sampler = DropRootClientSpans()

    def decision(kind: SpanKind) -> bool:
        return sampler.should_sample(None, 1, "x", kind=kind).decision == Decision.RECORD_AND_SAMPLE

    assert not decision(SpanKind.CLIENT)
    assert decision(SpanKind.SERVER)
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
