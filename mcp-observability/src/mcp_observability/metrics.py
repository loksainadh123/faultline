"""`query_metrics`: named query templates over Prometheus.

The model never writes PromQL. It picks a template, a service and a time range;
the server owns the query (ADR 0009). That keeps the tool read-only by
construction, bounds what a query can cost, and means every metric name and
label here was checked against the running stack.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, Field

from mcp_observability.errors import ToolCallError
from mcp_observability.prometheus import PrometheusClient, RangeSeries
from mcp_observability.toolkit import ToolFn, ToolOutput
from mcp_observability.topology import Service

Minutes = Annotated[
    int, Field(ge=1, le=60, description="How far back from now to look, in minutes.")
]

MAX_SERIES = 10
# Aim for about this many points per series, whatever the range.
TARGET_POINTS = 30
MIN_STEP_S = 15  # Prometheus scrapes every 15 s; a finer step only repeats samples.

# Real traffic only: health checks and scrapes are left out, as in the alert rules.
_REAL_HTTP = 'uri!~"/health/.*|/actuator/.*|/metrics"'

_JAVA = frozenset({Service.ORDER, Service.PAYMENT})
_ALL = frozenset(Service)
_HTTP_SERVERS = frozenset({Service.ORDER, Service.INVENTORY})


class MetricTemplate(StrEnum):
    REQUEST_RATE = "request_rate"
    HTTP_ERROR_RATIO = "http_error_ratio"
    P99_LATENCY = "p99_latency"
    OUTBOUND_P99_LATENCY = "outbound_p99_latency"
    OUTBOUND_ERROR_RATIO = "outbound_error_ratio"
    CONSUMER_THROUGHPUT = "consumer_throughput"
    CONSUMER_ERROR_RATIO = "consumer_error_ratio"
    DB_POOL_PENDING = "db_pool_pending"
    DB_POOL_UTILIZATION = "db_pool_utilization"
    CIRCUIT_BREAKER_STATE = "circuit_breaker_state"
    DLQ_RATE = "dlq_rate"
    MEMORY_RATIO = "memory_ratio"
    CPU_CORES = "cpu_cores"
    UP = "up"
    CONSUMER_RUNNING = "consumer_running"


@dataclass(frozen=True)
class Template:
    meaning: str
    unit: str
    services: frozenset[Service]
    # (job, window) -> PromQL. `job` comes from the Service enum, never from free text.
    promql: Callable[[str, str], str]


def _ratio(part: str, total: str) -> str:
    """part / total, where "no part series" means 0 rather than no data.

    `sum(rate(errors))` has no series at all while nothing fails, and dividing nothing
    gives nothing, so a healthy service would look like a silent one. `0 * total` fills
    in zeros with the same labels as the total, and only where there is traffic.
    """
    return f"({part} or 0 * {total}) / {total}"


def _div(numerator: str, denominator: str) -> str:
    """A plain ratio of two gauges that are always reported together."""
    return f"{numerator} / {denominator}"


TEMPLATES: dict[MetricTemplate, Template] = {
    MetricTemplate.REQUEST_RATE: Template(
        meaning="HTTP requests served per second (health checks and scrapes excluded)",
        unit="requests/s",
        services=_HTTP_SERVERS,
        promql=lambda j, w: (
            f'sum(rate(http_server_requests_seconds_count{{job="{j}", {_REAL_HTTP}}}[{w}]))'
        ),
    ),
    MetricTemplate.HTTP_ERROR_RATIO: Template(
        meaning="share of HTTP requests answered with a 5xx status",
        unit="ratio 0-1",
        services=_HTTP_SERVERS,
        promql=lambda j, w: _ratio(
            "sum(rate(http_server_requests_seconds_count"
            f'{{job="{j}", status=~"5..", {_REAL_HTTP}}}[{w}]))',
            f'sum(rate(http_server_requests_seconds_count{{job="{j}", {_REAL_HTTP}}}[{w}]))',
        ),
    ),
    MetricTemplate.P99_LATENCY: Template(
        meaning="99th percentile time to serve an HTTP request, per endpoint",
        unit="seconds",
        services=_HTTP_SERVERS,
        promql=lambda j, w: (
            "histogram_quantile(0.99, sum by (uri, le) "
            f'(rate(http_server_requests_seconds_bucket{{job="{j}", {_REAL_HTTP}}}[{w}])))'
        ),
    ),
    MetricTemplate.OUTBOUND_P99_LATENCY: Template(
        meaning="99th percentile duration of HTTP calls this service makes, per called service",
        unit="seconds",
        services=frozenset({Service.PAYMENT}),
        promql=lambda j, w: (
            "histogram_quantile(0.99, sum by (client_name, le) "
            f'(rate(http_client_requests_seconds_bucket{{job="{j}"}}[{w}])))'
        ),
    ),
    MetricTemplate.OUTBOUND_ERROR_RATIO: Template(
        # A 402 card decline is a normal answer (outcome CLIENT_ERROR) and is not counted.
        meaning=(
            "share of outbound HTTP calls that got a 5xx or no answer at all (timeout, "
            "refused connection), per called service; card declines are not errors"
        ),
        unit="ratio 0-1",
        services=frozenset({Service.PAYMENT}),
        promql=lambda j, w: _ratio(
            "sum by (client_name) (rate(http_client_requests_seconds_count"
            f'{{job="{j}", outcome=~"SERVER_ERROR|UNKNOWN"}}[{w}]))',
            f'sum by (client_name) (rate(http_client_requests_seconds_count{{job="{j}"}}[{w}]))',
        ),
    ),
    MetricTemplate.CONSUMER_THROUGHPUT: Template(
        meaning=(
            "Kafka messages handled per second (Java services count every attempt, "
            "so retries count too)"
        ),
        unit="messages/s",
        services=_ALL,
        promql=lambda j, w: (
            f'sum(rate(spring_kafka_listener_seconds_count{{job="{j}"}}[{w}]))'
            f' or sum(rate(consumer_messages_total{{job="{j}"}}[{w}]))'
        ),
    ),
    MetricTemplate.CONSUMER_ERROR_RATIO: Template(
        meaning=(
            "share of Kafka message handling attempts that failed "
            "(retried, skipped or dead-lettered)"
        ),
        unit="ratio 0-1",
        services=_ALL,
        promql=lambda j, w: (
            _ratio(
                f'sum(rate(spring_kafka_listener_seconds_count{{job="{j}", error!="none"}}[{w}]))',
                f'sum(rate(spring_kafka_listener_seconds_count{{job="{j}"}}[{w}]))',
            )
            + " or "
            + _ratio(
                f'sum(rate(consumer_messages_total{{job="{j}", outcome!="success"}}[{w}]))',
                f'sum(rate(consumer_messages_total{{job="{j}"}}[{w}]))',
            )
        ),
    ),
    MetricTemplate.DB_POOL_PENDING: Template(
        meaning="most requests waiting for a database connection at any scrape in the step",
        unit="waiting requests",
        services=_ALL,
        promql=lambda j, w: (
            f'max(max_over_time(hikaricp_connections_pending{{job="{j}"}}[{w}]))'
            f' or max(max_over_time(db_pool_connections_pending{{job="{j}"}}[{w}]))'
        ),
    ),
    MetricTemplate.DB_POOL_UTILIZATION: Template(
        meaning="highest share of the database pool's connections in use during the step",
        unit="ratio 0-1",
        services=_ALL,
        promql=lambda j, w: (
            _div(
                f'max(max_over_time(hikaricp_connections_active{{job="{j}"}}[{w}]))',
                f'max(hikaricp_connections_max{{job="{j}"}})',
            )
            + " or "
            + _div(
                f'max(max_over_time(db_pool_connections_active{{job="{j}"}}[{w}]))',
                f'max(db_pool_connections_max{{job="{j}"}})',
            )
        ),
    ),
    MetricTemplate.CIRCUIT_BREAKER_STATE: Template(
        # It flips between open and half-open while the provider stays bad, so "was it in
        # this state at any scrape", not the last value.
        meaning=(
            "1 if the payment provider's circuit breaker was in that state at any scrape "
            "in the step, else 0; one series per state"
        ),
        unit="0 or 1",
        services=frozenset({Service.PAYMENT}),
        promql=lambda j, w: (
            "max by (state) (max_over_time(resilience4j_circuitbreaker_state"
            f'{{job="{j}", state=~"closed|open|half_open"}}[{w}]))'
        ),
    ),
    MetricTemplate.DLQ_RATE: Template(
        # payment-service is the only producer to the DLQ, so the broker's topic counter is its.
        meaning="messages sent to the dead-letter topic payments.dlq per minute",
        unit="messages/min",
        services=frozenset({Service.PAYMENT}),
        promql=lambda j, w: (
            "sum(rate(redpanda_kafka_records_produced_total"
            f'{{redpanda_topic="payments.dlq"}}[{w}])) * 60'
        ),
    ),
    MetricTemplate.MEMORY_RATIO: Template(
        meaning=(
            "container memory working set as a share of its limit; the container is OOM-killed at 1"
        ),
        unit="ratio 0-1",
        services=_ALL,
        promql=lambda j, w: _div(
            f'max(container_memory_working_set_bytes{{job="{j}"}})',
            f'max(container_memory_limit_bytes{{job="{j}"}})',
        ),
    ),
    MetricTemplate.CPU_CORES: Template(
        meaning="CPU used by the service process, in cores",
        unit="cores",
        services=_ALL,
        promql=lambda j, w: (
            f'sum(rate(process_cpu_seconds_total{{job="{j}"}}[{w}]))'
            f' or sum(rate(process_cpu_time_ns_total{{job="{j}"}}[{w}])) / 1e9'
        ),
    ),
    MetricTemplate.UP: Template(
        meaning="1 if Prometheus could scrape the service, 0 if not",
        unit="0 or 1",
        services=_ALL,
        promql=lambda j, w: f'max(up{{job="{j}"}})',
    ),
    MetricTemplate.CONSUMER_RUNNING: Template(
        # The Python services keep answering HTTP after their consumer task dies.
        meaning="1 if the service's Kafka consumer task is running, 0 if it stopped",
        unit="0 or 1",
        services=_ALL - _JAVA,
        promql=lambda j, w: f'max(consumer_running{{job="{j}"}})',
    ),
}


def describe_templates() -> str:
    lines = [
        "Query a service's metrics over the last `minutes` using a named template. "
        "Templates (unit; services):"
    ]
    for name, template in TEMPLATES.items():
        services = ", ".join(sorted(template.services))
        lines.append(f"- {name}: {template.meaning} ({template.unit}; {services})")
    lines.append(
        "Returns up to 10 series of about 30 points, each with min, max and last; "
        "null points mean no data at that time."
    )
    return "\n".join(lines)


class Series(BaseModel):
    labels: dict[str, str]
    # [time (UTC, ISO 8601), value or null]
    points: list[tuple[str, float | None]]
    min: float | None
    max: float | None
    last: float | None


class MetricsResult(ToolOutput):
    items_field = "series"

    template: MetricTemplate
    service: Service
    meaning: str
    unit: str
    start: str
    end: str
    step_seconds: int
    promql: str
    series: list[Series]


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    step_s: int

    @property
    def rate_window(self) -> str:
        # Each rate covers at least a minute, and at least one step so no sample is skipped.
        return f"{max(60, self.step_s)}s"


def window(now: datetime, minutes: int) -> Window:
    step_s = max(MIN_STEP_S, minutes * 60 // TARGET_POINTS)
    return Window(start=now - timedelta(minutes=minutes), end=now, step_s=step_s)


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _round(value: float | None) -> float | None:
    # Four significant digits are plenty to reason about, and cost far fewer tokens.
    return None if value is None else float(f"{value:.4g}")


def to_series(raw: list[RangeSeries]) -> tuple[list[Series], bool]:
    """Shape Prometheus series for the model: the MAX_SERIES with the highest peaks."""
    shaped = []
    for item in raw:
        values = [v for _, v in item.points if v is not None]
        shaped.append(
            Series(
                labels={k: v for k, v in item.labels.items() if k != "__name__"},
                points=[(iso(ts), _round(v)) for ts, v in item.points],
                min=_round(min(values)) if values else None,
                max=_round(max(values)) if values else None,
                last=_round(item.points[-1][1]) if item.points else None,
            )
        )
    shaped.sort(key=lambda s: s.max if s.max is not None else float("-inf"), reverse=True)
    return shaped[:MAX_SERIES], len(shaped) > MAX_SERIES


def make_query_metrics(
    prometheus: PrometheusClient, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ToolFn:
    async def query_metrics(
        template: MetricTemplate, service: Service, minutes: Minutes = 15
    ) -> MetricsResult:
        spec = TEMPLATES[template]
        if service not in spec.services:
            applies = ", ".join(sorted(spec.services))
            raise ToolCallError(
                f"template {template} does not apply to {service}; it applies to: {applies}"
            )
        span = window(now(), minutes)
        promql = spec.promql(service.value, span.rate_window)
        series, cut = to_series(
            await prometheus.query_range(promql, span.start, span.end, span.step_s)
        )
        return MetricsResult(
            template=template,
            service=service,
            meaning=spec.meaning,
            unit=spec.unit,
            start=iso(span.start.timestamp()),
            end=iso(span.end.timestamp()),
            step_seconds=span.step_s,
            promql=promql,
            series=series,
            truncated=cut,
        )

    return query_metrics
