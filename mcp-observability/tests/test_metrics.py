import re

import httpx
import pytest

from mcp_observability.errors import ToolCallError
from mcp_observability.metrics import (
    MAX_SERIES,
    TEMPLATES,
    MetricsResult,
    MetricTemplate,
    describe_templates,
    make_query_metrics,
    to_series,
    window,
)
from mcp_observability.prometheus import PrometheusClient, RangeSeries
from mcp_observability.toolkit import ToolFn
from mcp_observability.topology import Service

from conftest import NOW, FakePrometheus, matrix


def tool(prometheus: FakePrometheus) -> ToolFn:
    return make_query_metrics(
        PrometheusClient("http://prometheus:9090", 2.0, prometheus.transport()), lambda: NOW
    )


@pytest.mark.parametrize(
    ("minutes", "step_s", "rate_window"),
    [(1, 15, "60s"), (5, 15, "60s"), (15, 30, "60s"), (30, 60, "60s"), (60, 120, "120s")],
)
def test_window_keeps_about_thirty_points(minutes: int, step_s: int, rate_window: str) -> None:
    span = window(NOW, minutes)
    assert span.end == NOW
    assert (span.end - span.start).total_seconds() == minutes * 60
    assert span.step_s == step_s
    # A rate never covers less than a step, or samples between steps would be skipped.
    assert span.rate_window == rate_window


@pytest.mark.parametrize(
    ("template", "service"),
    [(t, s) for t, spec in TEMPLATES.items() for s in sorted(spec.services)],
)
def test_every_template_queries_only_its_service(
    template: MetricTemplate, service: Service
) -> None:
    promql = TEMPLATES[template].promql(service.value, "60s")
    jobs = set(re.findall(r'job="([^"]+)"', promql))
    if template is MetricTemplate.DLQ_RATE:
        # The DLQ topic's counter lives on the broker; payment-service is its only producer.
        assert jobs == set()
        assert 'redpanda_topic="payments.dlq"' in promql
    else:
        assert jobs == {service.value}
    assert promql.count("(") == promql.count(")")
    assert promql.count("{") == promql.count("}")


def test_every_template_applies_to_some_service_and_is_described() -> None:
    assert set(TEMPLATES) == set(MetricTemplate)
    description = describe_templates()
    for template, spec in TEMPLATES.items():
        assert spec.services
        assert f"- {template}: " in description


def test_error_ratios_read_zero_when_nothing_fails() -> None:
    # "or 0 * total": with traffic but no errors the ratio is 0, not missing.
    promql = TEMPLATES[MetricTemplate.HTTP_ERROR_RATIO].promql("order-service", "60s")
    assert " or 0 * sum(rate(http_server_requests_seconds_count" in promql


async def test_returns_shaped_series_and_the_query_that_ran(prometheus: FakePrometheus) -> None:
    prometheus.respond = lambda _: httpx.Response(
        200, json=matrix(({"__name__": "x", "uri": "/orders"}, [0.1, 0.123456, "NaN", 0.05]))
    )
    result = await tool(prometheus)(
        template=MetricTemplate.P99_LATENCY, service=Service.ORDER, minutes=15
    )
    assert isinstance(result, MetricsResult)
    assert result.promql == prometheus.queries[0]
    assert 'job="order-service"' in result.promql
    assert result.unit == "seconds"
    assert result.start == "2026-12-14T11:45:00Z"
    assert result.end == "2026-12-14T12:00:00Z"
    assert result.step_seconds == 30
    (series,) = result.series
    assert series.labels == {"uri": "/orders"}
    assert series.points[1] == ("2026-12-14T11:45:30Z", 0.1235)
    assert series.points[2][1] is None
    assert (series.min, series.max, series.last) == (0.05, 0.1235, 0.05)
    assert not result.truncated


async def test_rejects_a_template_for_a_service_it_does_not_cover(
    prometheus: FakePrometheus,
) -> None:
    with pytest.raises(ToolCallError, match="applies to: payment-service"):
        await tool(prometheus)(template=MetricTemplate.DLQ_RATE, service=Service.ORDER)
    assert prometheus.requests == []


def test_to_series_keeps_the_highest_peaks() -> None:
    raw = [RangeSeries({"n": str(i)}, [(0.0, float(i)), (15.0, None)]) for i in range(15)]
    raw.append(RangeSeries({"n": "empty"}, [(0.0, None)]))
    series, cut = to_series(raw)
    assert cut
    assert len(series) == MAX_SERIES
    assert [s.labels["n"] for s in series[:3]] == ["14", "13", "12"]
    assert series[0].last is None  # the last point had no data


def test_to_series_puts_series_without_data_last() -> None:
    raw = [RangeSeries({"n": "empty"}, []), RangeSeries({"n": "one"}, [(0.0, 1.0)])]
    series, cut = to_series(raw)
    assert not cut
    assert [s.labels["n"] for s in series] == ["one", "empty"]
    assert (series[1].min, series[1].max, series[1].last) == (None, None, None)
