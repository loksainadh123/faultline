import json
from collections.abc import Callable

import httpx
import pytest

from chaos.clients import PrometheusClient, Provider, Toxiproxy, ready

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_toxiproxy_adds_a_toxic_to_every_connection() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    Toxiproxy(client(handler), "http://tp").add_toxic(
        "orders-db", "slow", "latency", "downstream", {"latency": 250}
    )
    assert seen[0].url == "http://tp/proxies/orders-db/toxics"
    assert json.loads(seen[0].content) == {
        "name": "slow",
        "type": "latency",
        "stream": "downstream",
        "toxicity": 1.0,
        "attributes": {"latency": 250},
    }


def test_removing_a_toxic_that_is_already_gone_is_fine() -> None:
    tp = Toxiproxy(client(lambda r: httpx.Response(404)), "http://tp")
    tp.remove_toxic("orders-db", "slow")


def test_other_toxiproxy_errors_are_raised() -> None:
    tp = Toxiproxy(client(lambda r: httpx.Response(500)), "http://tp")
    with pytest.raises(httpx.HTTPStatusError):
        tp.remove_toxic("orders-db", "slow")
    with pytest.raises(httpx.HTTPStatusError):
        tp.set_enabled("redis", False)


def test_provider_config_round_trip() -> None:
    stored: dict[str, object] = {"latency_ms": 50}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            stored.clear()
            stored.update(json.loads(request.content))
        return httpx.Response(200, json=stored)

    provider = Provider(client(handler), "http://sim/")
    provider.put_config({"latency_ms": 3000})
    assert provider.config() == {"latency_ms": 3000}


def test_prometheus_query_returns_one_sample_per_series() -> None:
    body = {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": {"job": "order-service"}, "value": [1.0, "0.42"]}],
        },
    }
    prometheus = PrometheusClient(client(lambda r: httpx.Response(200, json=body)), "http://p")
    [sample] = prometheus.query("up")
    assert sample.labels == {"job": "order-service"}
    assert sample.value == 0.42


def test_prometheus_errors_in_the_body_are_raised() -> None:
    body = {"status": "error", "error": "parse error"}
    prometheus = PrometheusClient(client(lambda r: httpx.Response(200, json=body)), "http://p")
    with pytest.raises(RuntimeError, match="parse error"):
        prometheus.query("up(")


def test_prometheus_alerts_include_pending_ones() -> None:
    alerts = [
        {"labels": {"alertname": "HighErrorRate", "job": "payment-service"}, "state": "pending"},
        {"labels": {"alertname": "DLQGrowth", "job": "payment-service"}, "state": "firing"},
    ]
    body = {"status": "success", "data": {"alerts": alerts}}
    prometheus = PrometheusClient(client(lambda r: httpx.Response(200, json=body)), "http://p")
    assert prometheus.alerts() == [
        "DLQGrowth{payment-service} firing",
        "HighErrorRate{payment-service} pending",
    ]


def test_ready_is_false_on_errors_and_timeouts() -> None:
    assert ready(client(lambda r: httpx.Response(200)), "http://s/health/ready")
    assert not ready(client(lambda r: httpx.Response(503)), "http://s/health/ready")

    def hang(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer", request=request)

    assert not ready(client(hang), "http://s/health/ready")
