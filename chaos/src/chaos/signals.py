"""The symptoms a scenario promises (ground_truth.expected_signals), as Prometheus queries.

Each query returns one series per affected service (label ``job``) while the symptom is
present, and nothing otherwise. The thresholds are the alert rules' (300 ms p99, 5% errors,
50 messages of lag; memory is the exception, see below), but the windows are 1 minute instead
of 5: these checks confirm that an injected fault has its effect, and that it is gone after
the revert, so they should follow the system closely. Paging is the alert rules' job.

A check looks at every service, not only the one a fault should hit. Where a symptom shows
up is part of what the agent has to work out; the run record keeps it.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class Signal(StrEnum):
    P99_LATENCY = "p99_latency"
    ERROR_RATE = "error_rate"
    CONSUMER_LAG = "consumer_lag"
    DB_POOL_SATURATION = "db_pool_saturation"
    CIRCUIT_BREAKER_OPEN = "circuit_breaker_open"
    DLQ_GROWTH = "dlq_growth"
    MEMORY_PRESSURE = "memory_pressure"
    CPU_SATURATION = "cpu_saturation"
    SERVICE_DOWN = "service_down"


# Real traffic only: health checks and scrapes are left out, as in the alert rules.
_REAL_HTTP = 'uri!~"/health/.*|/actuator/.*|/metrics"'

QUERIES: dict[Signal, str] = {
    Signal.P99_LATENCY: (
        "histogram_quantile(0.99, sum by (job, le) "
        f"(rate(http_server_requests_seconds_bucket{{{_REAL_HTTP}}}[1m]))) > 0.3"
    ),
    # HTTP requests answered 5xx, or Kafka messages whose handling failed (Java: listener
    # attempts that threw; Python: messages skipped or retried).
    Signal.ERROR_RATE: (
        "sum by (job) (rate(http_server_requests_seconds_count"
        f'{{status=~"5..", {_REAL_HTTP}}}[1m]))'
        f" / sum by (job) (rate(http_server_requests_seconds_count{{{_REAL_HTTP}}}[1m])) > 0.05"
        ' or sum by (job) (rate(spring_kafka_listener_seconds_count{error!="none"}[1m]))'
        " / sum by (job) (rate(spring_kafka_listener_seconds_count[1m])) > 0.05"
        ' or sum by (job) (rate(consumer_messages_total{outcome!="success"}[1m]))'
        " / sum by (job) (rate(consumer_messages_total[1m])) > 0.05"
    ),
    # Consumer groups are named after their service.
    Signal.CONSUMER_LAG: (
        'label_replace(sum by (redpanda_group) (redpanda_kafka_consumer_group_lag_sum) > 50, "job", "$1", "redpanda_group", "(.*)")'  # noqa: E501
    ),
    # Somebody waited for a connection in the last minute. A gauge sampled every 15 s, so
    # the max over the window, not the last value.
    Signal.DB_POOL_SATURATION: (
        "max by (job) (max_over_time(hikaricp_connections_pending[1m])) > 0"
        " or max by (job) (max_over_time(db_pool_connections_pending[1m])) > 0"
    ),
    # The breaker was open at some scrape in the last minute. It alternates between open
    # and half-open while the provider stays bad, so the last value alone would flicker.
    Signal.CIRCUIT_BREAKER_OPEN: (
        'max by (job) (max_over_time(resilience4j_circuitbreaker_state{state="open"}[1m])) > 0'
    ),
    # Anything dead-lettered in the last minute. payment-service is the only producer to the
    # DLQ (as in the DLQGrowth alert), so the series is labeled with it.
    Signal.DLQ_GROWTH: (
        'label_replace(sum(increase(redpanda_kafka_records_produced_total{redpanda_topic="payments.dlq"}[1m])) > 0, "job", "payment-service", "", "")'  # noqa: E501
    ),
    # Near the limit and still climbing: working set above 80% of the limit, and more than
    # 8 MiB of growth within the last minute. Lower than the MemoryNearLimit alert's 90%:
    # without swap (ADR 0008) a leak is OOM-killed at about 90%, often before a scrape sees it
    # above (measured: 88%, then killed within 15 s). The growth condition is what keeps a
    # healthy JVM out: payment-service sits flat at ~84%, moving 3 MiB at most. Max and min
    # over the window, because the service reports these itself and stops when it is killed.
    # Tested with promtool: infra/prometheus/tests/chaos-signals.test.yml.
    Signal.MEMORY_PRESSURE: (
        "max by (job) (max_over_time(container_memory_working_set_bytes[1m]))"
        " / max by (job) (max_over_time(container_memory_limit_bytes[1m])) > 0.8"
        " and max by (job) (max_over_time(container_memory_working_set_bytes[1m]))"
        " - max by (job) (min_over_time(container_memory_working_set_bytes[1m])) > 8388608"
    ),
    # More than half a core, averaged over a minute (Python: seconds; JVM: nanoseconds).
    Signal.CPU_SATURATION: (
        "sum by (job) (rate(process_cpu_seconds_total[1m])) > 0.5"
        " or sum by (job) (rate(process_cpu_time_ns_total[1m])) / 1e9 > 0.5"
    ),
    # Not scrapable, or alive with a dead Kafka consumer (as in the ServiceDown alert).
    Signal.SERVICE_DOWN: "up == 0 or consumer_running == 0",
}


@dataclass(frozen=True)
class Sample:
    labels: dict[str, str]
    value: float


class Prometheus(Protocol):
    def query(self, promql: str) -> list[Sample]: ...


def observe(prometheus: Prometheus, signals: list[Signal]) -> dict[Signal, dict[str, float]]:
    """The given signals that are present now, each with the value per affected service."""
    present: dict[Signal, dict[str, float]] = {}
    for signal in signals:
        by_job = {s.labels.get("job", "?"): s.value for s in prometheus.query(QUERIES[signal])}
        if by_job:
            present[signal] = by_job
    return present
