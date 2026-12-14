"""`get_kafka_lag`: how far a consumer group is behind, from the broker's own metrics.

Lag alone can't tell a stalled consumer from a slow one, so the result also has
the commit rate (stalled: zero) and the group's member count (zero: the
consumer left the group, e.g. its service is down).
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel

from mcp_observability.metrics import Minutes, Series, iso, to_series, window
from mcp_observability.prometheus import PrometheusClient
from mcp_observability.toolkit import ToolFn, ToolOutput
from mcp_observability.topology import ConsumerGroup


class Measure(BaseModel):
    name: str
    meaning: str
    unit: str
    promql: str
    series: list[Series]


class KafkaLagResult(ToolOutput):
    items_field = "measures"

    consumer_group: ConsumerGroup
    start: str
    end: str
    step_seconds: int
    measures: list[Measure]


# (name, meaning, unit, (group, rate window) -> PromQL)
_MEASURES: list[tuple[str, str, str, Callable[[str, str], str]]] = [
    (
        "total_lag",
        "messages not yet consumed, summed over the group's partitions",
        "messages",
        lambda g, w: f'sum(redpanda_kafka_consumer_group_lag_sum{{redpanda_group="{g}"}})',
    ),
    (
        "max_partition_lag",
        "lag of the group's most-behind partition",
        "messages",
        lambda g, w: f'max(redpanda_kafka_consumer_group_lag_max{{redpanda_group="{g}"}})',
    ),
    (
        "commit_rate",
        "offsets committed per second, per topic; 0 while messages wait means a stalled consumer",
        "messages/s",
        lambda g, w: (
            "sum by (redpanda_topic) (rate(redpanda_kafka_consumer_group_committed_offset"
            f'{{redpanda_group="{g}"}}[{w}]))'
        ),
    ),
    (
        "members",
        "consumers in the group; 0 means none is connected",
        "consumers",
        lambda g, w: f'sum(redpanda_kafka_consumer_group_consumers{{redpanda_group="{g}"}})',
    ),
]


def make_get_kafka_lag(
    prometheus: PrometheusClient, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> ToolFn:
    async def get_kafka_lag(consumer_group: ConsumerGroup, minutes: Minutes = 15) -> KafkaLagResult:
        """Kafka consumer lag for one consumer group over the last `minutes`: total lag,
        the most-behind partition, commit rate per topic and connected members. Each
        service consumes under a group named after itself."""
        span = window(now(), minutes)
        queries = [build(consumer_group.value, span.rate_window) for *_, build in _MEASURES]
        results = await asyncio.gather(
            *(prometheus.query_range(q, span.start, span.end, span.step_s) for q in queries)
        )
        measures = [
            Measure(name=name, meaning=meaning, unit=unit, promql=promql, series=to_series(raw)[0])
            for (name, meaning, unit, _), promql, raw in zip(
                _MEASURES, queries, results, strict=True
            )
        ]
        return KafkaLagResult(
            consumer_group=consumer_group,
            start=iso(span.start.timestamp()),
            end=iso(span.end.timestamp()),
            step_seconds=span.step_s,
            measures=measures,
        )

    return get_kafka_lag
