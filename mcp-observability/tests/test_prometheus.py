from datetime import timedelta

import httpx
import pytest

from mcp_observability.prometheus import PrometheusClient
from mcp_observability.toolkit import ToolCallError

from conftest import NOW, FakePrometheus, matrix


def client(prometheus: FakePrometheus) -> PrometheusClient:
    return PrometheusClient("http://prometheus:9090", 2.0, prometheus.transport())


async def query(prometheus: FakePrometheus) -> list[object]:
    return list(await client(prometheus).query_range("up", NOW - timedelta(minutes=15), NOW, 30))


async def test_sends_the_range_and_parses_the_matrix(prometheus: FakePrometheus) -> None:
    prometheus.respond = lambda _: httpx.Response(
        200, json=matrix(({"__name__": "up", "job": "a"}, [1, "NaN", "+Inf", 0.5]))
    )
    series = await client(prometheus).query_range("up", NOW - timedelta(minutes=15), NOW, 30)
    params = prometheus.requests[0].url.params
    assert params["query"] == "up"
    assert params["step"] == "30s"
    assert float(params["end"]) == NOW.timestamp()
    assert float(params["end"]) - float(params["start"]) == 900
    assert series[0].labels == {"__name__": "up", "job": "a"}
    # NaN and Inf can't be sent as JSON: they become None.
    assert [v for _, v in series[0].points] == [1.0, None, None, 0.5]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(400, json={"status": "error", "error": "parse error at char 3"}),
            "rejected the request \\(HTTP 400\\): parse error at char 3",
        ),
        (httpx.Response(502, text="<html>bad gateway</html>"), "HTTP 502.*bad gateway"),
        (
            httpx.Response(200, json={"status": "success", "data": {"resultType": "vector"}}),
            "expected a matrix",
        ),
        (httpx.Response(200, json={"status": "error"}), "answered without success"),
    ],
)
async def test_bad_answers_become_tool_errors(
    prometheus: FakePrometheus, response: httpx.Response, message: str
) -> None:
    prometheus.respond = lambda _: response
    with pytest.raises(ToolCallError, match=message):
        await query(prometheus)


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectError("refused"), "unreachable \\(ConnectError\\)"),
        (httpx.ReadTimeout("slow"), "did not answer within 2s"),
    ],
)
async def test_transport_failures_become_tool_errors(
    prometheus: FakePrometheus, error: Exception, message: str
) -> None:
    def fail(_: str) -> httpx.Response:
        raise error

    prometheus.respond = fail
    with pytest.raises(ToolCallError, match=message):
        await query(prometheus)
