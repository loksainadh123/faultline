"""`get_trace` and `find_slow_spans`: traces from Tempo.

Spans carry dozens of attributes (socket addresses, client ids, offsets); only the
ones that help explain a request are returned, cut to a sane length, so a trace of
a hundred spans still fits the size cap.
"""

import base64
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import BaseModel, Field

from mcp_observability.errors import ToolCallError
from mcp_observability.http_json import Backend
from mcp_observability.metrics import Minutes, iso, window
from mcp_observability.toolkit import ToolFn, ToolOutput
from mcp_observability.topology import Service

TraceId = Annotated[
    str,
    Field(
        pattern=r"^[0-9a-fA-F]{1,32}$",
        description="Trace id in hex, as search_logs or find_slow_spans return it.",
    ),
]

# Attributes worth showing, by what they tell about a span.
KEPT_ATTRIBUTES = (
    # HTTP (Java: uri/method/status/outcome; Python: http.*)
    "http.route",
    "http.method",
    "http.status_code",
    "uri",
    "method",
    "status",
    "outcome",
    "exception",
    "client.name",
    "peer.service",
    # Database
    "db.system",
    "db.operation",
    "db.statement",
    "jdbc.query[0]",
    # Kafka
    "messaging.destination.name",
    "messaging.operation",
    "messaging.kafka.message.key",
    "error.type",
)
MAX_ATTRIBUTE_CHARS = 200
MAX_SLOW_SPANS = 25
SEARCH_TRACES = 50
SPANS_PER_TRACE = 5


class Span(BaseModel):
    span_id: str
    parent_span_id: str | None
    service: str
    name: str
    kind: str
    start_offset_ms: float
    duration_ms: float
    error: bool
    # The error's message, or the exception recorded on the span.
    error_detail: str | None = None
    attributes: dict[str, str]


class TraceResult(ToolOutput):
    items_field = "spans"

    trace_id: str
    start: str
    duration_ms: float
    services: list[str]
    span_count: int
    error_span_count: int
    # In start order; start_offset_ms counts from the trace's first span.
    spans: list[Span]


class SlowSpan(BaseModel):
    trace_id: str
    span_id: str
    name: str
    kind: str
    start: str
    duration_ms: float
    error: bool
    attributes: dict[str, str]


class SlowSpansResult(ToolOutput):
    items_field = "spans"

    service: Service
    min_duration_ms: int
    errors_only: bool
    start: str
    end: str
    traceql: str
    # Tempo returns the most recent matching traces; slowest spans among them first.
    traces_searched: int
    spans: list[SlowSpan]


def _cut(text: str) -> str:
    if len(text) <= MAX_ATTRIBUTE_CHARS:
        return text
    return text[:MAX_ATTRIBUTE_CHARS] + f"... [{len(text) - MAX_ATTRIBUTE_CHARS} more chars]"


def _value(any_value: dict[str, Any]) -> str:
    """An OTLP AnyValue as text."""
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in any_value:
            return str(any_value[key])
    return str(any_value)


def _hex_id(b64: str) -> str:
    # Tempo's v2 trace API encodes ids in base64; logs and search results use hex.
    return base64.b64decode(b64).hex()


def _ms(nanos: int) -> float:
    return round(nanos / 1e6, 3)


def _span(raw: dict[str, Any], service: str, trace_start_ns: int) -> Span:
    attributes = {a["key"]: _value(a["value"]) for a in raw.get("attributes", [])}
    status = raw.get("status", {})
    error = status.get("code") == "STATUS_CODE_ERROR"
    detail = status.get("message")
    for event in raw.get("events", []):
        if event.get("name") == "exception":
            ev = {a["key"]: _value(a["value"]) for a in event.get("attributes", [])}
            detail = f"{ev.get('exception.type', '?')}: {ev.get('exception.message', '')}"
            break
    start = int(raw["startTimeUnixNano"])
    parent = raw.get("parentSpanId")
    return Span(
        span_id=_hex_id(raw["spanId"]),
        parent_span_id=_hex_id(parent) if parent else None,
        service=service,
        name=raw["name"],
        kind=raw.get("kind", "SPAN_KIND_UNSPECIFIED").removeprefix("SPAN_KIND_").lower(),
        start_offset_ms=_ms(start - trace_start_ns),
        duration_ms=_ms(int(raw["endTimeUnixNano"]) - start),
        error=error,
        error_detail=_cut(detail) if detail else None,
        attributes={k: _cut(attributes[k]) for k in KEPT_ATTRIBUTES if k in attributes},
    )


def trace_result(trace_id: str, trace: dict[str, Any]) -> TraceResult:
    raw_spans = [
        (raw, _service_name(rs))
        for rs in trace.get("resourceSpans", [])
        for scope in rs.get("scopeSpans", [])
        for raw in scope.get("spans", [])
    ]
    if not raw_spans:
        raise ToolCallError(f"trace {trace_id} has no spans")
    first = min(int(raw["startTimeUnixNano"]) for raw, _ in raw_spans)
    last = max(int(raw["endTimeUnixNano"]) for raw, _ in raw_spans)
    spans = sorted(
        (_span(raw, service, first) for raw, service in raw_spans),
        key=lambda s: s.start_offset_ms,
    )
    return TraceResult(
        trace_id=trace_id,
        start=datetime.fromtimestamp(first / 1e9, UTC).isoformat(timespec="milliseconds"),
        duration_ms=_ms(last - first),
        services=sorted({s.service for s in spans}),
        span_count=len(spans),
        error_span_count=sum(s.error for s in spans),
        spans=spans,
    )


def _service_name(resource_spans: dict[str, Any]) -> str:
    for attribute in resource_spans.get("resource", {}).get("attributes", []):
        if attribute["key"] == "service.name":
            return _value(attribute["value"])
    return "unknown"


def build_traceql(service: Service, min_duration_ms: int, errors_only: bool) -> str:
    condition = f'resource.service.name = "{service.value}" && duration > {min_duration_ms}ms'
    if errors_only:
        condition += " && status = error"
    selected = ", ".join(
        ["name", "kind", "status"]
        + [f"span.{key}" for key in ("http.route", "uri", "status", "peer.service", "db.system")]
        + ["span.client.name", "span.messaging.destination.name"]
    )
    return f"{{ {condition} }} | select({selected})"


def slow_spans(search: dict[str, Any]) -> tuple[list[SlowSpan], int]:
    traces = search.get("traces", [])
    spans = []
    for trace in traces:
        for span_set in trace.get("spanSets", []):
            for raw in span_set.get("spans", []):
                attributes = {a["key"]: _value(a["value"]) for a in raw.get("attributes", [])}
                kind = attributes.pop("kind", "unspecified")
                # Tempo's select() reports a missing attribute as the string "nil".
                status = attributes.pop("status", "unset")
                attributes.pop("service.name", None)
                spans.append(
                    SlowSpan(
                        trace_id=trace["traceID"].zfill(32),
                        span_id=raw["spanID"],
                        name=raw.get("name", ""),
                        kind=kind,
                        start=datetime.fromtimestamp(
                            int(raw["startTimeUnixNano"]) / 1e9, UTC
                        ).isoformat(timespec="milliseconds"),
                        duration_ms=_ms(int(raw["durationNanos"])),
                        error=status == "error",
                        attributes={k: _cut(v) for k, v in attributes.items() if v != "nil"},
                    )
                )
    spans.sort(key=lambda s: s.duration_ms, reverse=True)
    return spans[:MAX_SLOW_SPANS], len(traces)


def make_get_trace(tempo: Backend) -> ToolFn:
    async def get_trace(trace_id: TraceId) -> TraceResult:
        """One trace, every span in start order: service, name, kind, offset from the
        trace start, duration, error flag and detail, and the attributes that explain
        it (route, status, SQL, topic, message key)."""
        # Tempo drops leading zeros in search results; logs keep all 32 digits.
        normalized = trace_id.lower().zfill(32)
        body = await tempo.get_json(f"/api/v2/traces/{normalized}", missing_ok=True)
        if body is None or not body.get("trace"):
            raise ToolCallError(
                f"trace {normalized} not found: traces are kept 24 h, and only requests "
                "made while trace export was on (make up-obs) are recorded"
            )
        return trace_result(normalized, body["trace"])

    return get_trace


def make_find_slow_spans(
    tempo: Backend, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ToolFn:
    async def find_slow_spans(
        service: Service,
        min_duration_ms: Annotated[
            int, Field(ge=1, le=60_000, description="Only spans slower than this.")
        ] = 300,
        errors_only: Annotated[bool, Field(description="Only spans that ended in error.")] = False,
        minutes: Minutes = 15,
    ) -> SlowSpansResult:
        """Spans of one service slower than `min_duration_ms` (default: the 300 ms latency
        SLO) in the last `minutes`, slowest first, with trace ids for get_trace. Searches
        the most recent 50 matching traces."""
        span = window(now(), minutes)
        traceql = build_traceql(service, min_duration_ms, errors_only)
        body = await tempo.get_json(
            "/api/search",
            {
                "q": traceql,
                "start": str(int(span.start.timestamp())),
                "end": str(int(span.end.timestamp())),
                "limit": str(SEARCH_TRACES),
                "spss": str(SPANS_PER_TRACE),
            },
        )
        spans, searched = slow_spans(body if isinstance(body, dict) else {})
        return SlowSpansResult(
            service=service,
            min_duration_ms=min_duration_ms,
            errors_only=errors_only,
            start=iso(span.start.timestamp()),
            end=iso(span.end.timestamp()),
            traceql=traceql,
            traces_searched=searched,
            spans=spans,
        )

    return find_slow_spans
