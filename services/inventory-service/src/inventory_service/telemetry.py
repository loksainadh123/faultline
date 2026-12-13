"""Tracing with OpenTelemetry: HTTP requests, Kafka messages and SQL queries.

Trace context arrives in a W3C `traceparent` header, on HTTP requests from payment-service and
on Kafka records published by payment-service's outbox relay, so a trace runs unbroken from
the order's HTTP request through every service. Spans are exported over OTLP only when
enabled; trace IDs are created and logged either way.
"""

import contextlib
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from aiokafka.structs import ConsumerRecord
from fastapi import FastAPI
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import (
    Decision,
    ParentBased,
    Sampler,
    SamplingResult,
)
from opentelemetry.trace import Link, SpanKind
from opentelemetry.util.types import Attributes
from psycopg import AsyncConnection

from inventory_service.config import Settings

SERVICE_NAME = "inventory-service"


class DropRootClientSpans(Sampler):
    """A database query that belongs to no request or message (the readiness check's
    SELECT 1, the schema setup at startup) would be a one-span trace that hides the real
    ones. Only root spans reach this sampler; children follow their parent's decision.

    It goes by span kind, not by a db.* attribute: the psycopg instrumentation sets its
    attributes only after the span has started, so the sampler never sees them. This
    service's only CLIENT spans are its SQL queries.
    """

    def should_sample(
        self,
        parent_context: Any,
        trace_id: int,
        name: str,
        kind: SpanKind | None = None,
        attributes: Attributes = None,
        links: Sequence[Link] | None = None,
        trace_state: Any = None,
    ) -> SamplingResult:
        if kind == SpanKind.CLIENT:
            return SamplingResult(Decision.DROP)
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self) -> str:
        return "DropRootClientSpans"


def create_tracer_provider(settings: Settings) -> TracerProvider:
    provider = TracerProvider(
        resource=Resource.create({"service.name": SERVICE_NAME}),
        sampler=ParentBased(root=DropRootClientSpans()),
    )
    if settings.traces_export_enabled:
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otlp_traces_endpoint))
        )
    return provider


def instrument_app(app: FastAPI, provider: TracerProvider) -> None:
    # Health checks and scrapes run every few seconds and would bury the real traces.
    # The ASGI "http receive"/"http send" spans time reading the body and writing the
    # response, two near-zero spans per request: left out.
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        excluded_urls="health/.*,metrics",
        exclude_spans=["receive", "send"],
    )


def instrument_connection(provider: TracerProvider) -> Any:
    """Returns a psycopg pool `configure` callback: every new connection gets query spans."""

    async def configure(conn: AsyncConnection[Any]) -> None:
        PsycopgInstrumentor.instrument_connection(conn, tracer_provider=provider)

    return configure


@contextlib.contextmanager
def consumer_span(provider: TracerProvider, record: ConsumerRecord) -> Iterator[trace.Span]:
    """A CONSUMER span for one Kafka record, continuing the producer's trace from the record's
    headers. Without a traceparent header (for example a message sent with rpk) it starts a
    new trace."""
    parent = propagate.extract(_headers(record.headers))
    key = record.key.decode(errors="replace") if record.key is not None else ""
    tracer = provider.get_tracer(__name__)
    with tracer.start_as_current_span(
        f"{record.topic} process",
        context=parent,
        kind=SpanKind.CONSUMER,
        attributes={
            "messaging.system": "kafka",
            "messaging.operation.type": "process",
            "messaging.destination.name": record.topic,
            "messaging.destination.partition.id": str(record.partition),
            "messaging.kafka.offset": record.offset,
            "messaging.kafka.message.key": key,
        },
    ) as span:
        yield span


def _headers(headers: Sequence[tuple[str, bytes]] | None) -> Mapping[str, str]:
    return {name: value.decode(errors="replace") for name, value in headers or ()}
