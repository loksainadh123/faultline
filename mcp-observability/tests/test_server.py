from typing import Any

import httpx
import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent
from starlette.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from mcp_observability.config import Settings
from mcp_observability.embeddings import HashingEmbedder
from mcp_observability.indexer import index
from mcp_observability.metrics import MetricTemplate
from mcp_observability.runbooks import load
from mcp_observability.server import create_app, create_server
from mcp_observability.topology import ConsumerGroup, Service

from conftest import (
    INDEXER_PASSWORD,
    NOW,
    REPO_ROOT,
    TOPOLOGY_FILE,
    FakeHttp,
    FakePrometheus,
    database,
    matrix,
)

RUNBOOKS = load(REPO_ROOT / "runbooks")

TOOL_NAMES = {
    "get_service_topology",
    "query_metrics",
    "get_kafka_lag",
    "search_logs",
    "get_trace",
    "find_slow_spans",
    "get_recent_deploys",
    "search_runbooks",
}


def make_server(settings: Settings, prometheus: FakePrometheus) -> MCPServer:
    return create_server(settings, transport=prometheus.transport(), now=lambda: NOW)


async def call(server: MCPServer, name: str, arguments: dict[str, Any]) -> CallToolResult:
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


def text(result: CallToolResult) -> str:
    return "\n".join(b.text for b in result.content if isinstance(b, TextContent))


async def test_lists_the_tools_with_closed_input_schemas(
    settings: Settings, prometheus: FakePrometheus
) -> None:
    async with Client(make_server(settings, prometheus)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == TOOL_NAMES
    for tool in tools.values():
        assert tool.annotations is not None and tool.annotations.read_only_hint is True
        assert tool.output_schema is not None
        assert tool.description

    schema = tools["query_metrics"].input_schema
    defs = schema["$defs"]
    assert set(defs["MetricTemplate"]["enum"]) == {t.value for t in MetricTemplate}
    assert set(defs["Service"]["enum"]) == {s.value for s in Service}
    assert schema["properties"]["minutes"]["minimum"] == 1
    assert schema["properties"]["minutes"]["maximum"] == 60
    assert "circuit_breaker_state" in (tools["query_metrics"].description or "")
    lag_defs = tools["get_kafka_lag"].input_schema["$defs"]
    assert set(lag_defs["ConsumerGroup"]["enum"]) == {g.value for g in ConsumerGroup}
    assert tools["get_service_topology"].input_schema.get("properties", {}) == {}


async def test_topology(settings: Settings, prometheus: FakePrometheus) -> None:
    result = await call(make_server(settings, prometheus), "get_service_topology", {})
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert "redis" in content["nodes"]
    assert content["tool_call_id"].startswith("tc_")
    assert prometheus.requests == []


async def test_query_metrics(settings: Settings, prometheus: FakePrometheus) -> None:
    prometheus.respond = lambda _: httpx.Response(
        200, json=matrix(({"state": "open"}, [0, 1, 1]), ({"state": "closed"}, [1, 0, 0]))
    )
    result = await call(
        make_server(settings, prometheus),
        "query_metrics",
        {"template": "circuit_breaker_state", "service": "payment-service", "minutes": 10},
    )
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert content["template"] == "circuit_breaker_state"
    assert [s["labels"]["state"] for s in content["series"]] == ["open", "closed"]
    assert content["promql"] == prometheus.queries[0]
    assert prometheus.requests[0].url.params["step"] == "20s"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"template": "up", "service": "redis"}, "Input should be"),
        ({"template": "rate(up[1m])", "service": "order-service"}, "Input should be"),
        ({"template": "up", "service": "order-service", "minutes": 600}, "less than or equal"),
        ({"template": "up", "service": "order-service", "promql": "up"}, "unknown argument"),
    ],
)
async def test_query_metrics_refuses_anything_outside_its_schema(
    settings: Settings, prometheus: FakePrometheus, arguments: dict[str, Any], message: str
) -> None:
    result = await call(make_server(settings, prometheus), "query_metrics", arguments)
    assert result.is_error
    assert message in text(result)
    assert "tool_call_id: tc_" in text(result)
    assert prometheus.requests == []


async def test_get_kafka_lag(settings: Settings, prometheus: FakePrometheus) -> None:
    prometheus.respond = lambda q: httpx.Response(
        200,
        json=matrix(
            ({"redpanda_topic": "orders.created"}, [3, 0])
            if "committed_offset" in q
            else ({}, [0, 120])
        ),
    )
    result = await call(
        make_server(settings, prometheus), "get_kafka_lag", {"consumer_group": "payment-service"}
    )
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    measures = {m["name"]: m for m in content["measures"]}
    assert list(measures) == ["total_lag", "max_partition_lag", "commit_rate", "members"]
    assert measures["total_lag"]["series"][0]["last"] == 120
    assert measures["commit_rate"]["series"][0]["labels"] == {"redpanda_topic": "orders.created"}
    assert all('redpanda_group="payment-service"' in q for q in prometheus.queries)


async def test_a_backend_outage_is_reported_not_raised(
    settings: Settings, prometheus: FakePrometheus
) -> None:
    def refuse(_: str) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    prometheus.respond = refuse
    result = await call(
        make_server(settings, prometheus),
        "query_metrics",
        {"template": "up", "service": "order-service"},
    )
    assert result.is_error
    assert "Prometheus is unreachable (ConnectError)" in text(result)


async def test_large_results_are_truncated_to_the_configured_size(
    prometheus: FakePrometheus,
) -> None:
    settings = Settings(topology_file=str(TOPOLOGY_FILE), max_result_bytes=4096)
    prometheus.respond = lambda _: httpx.Response(
        200, json=matrix(*(({"uri": f"/u{i}"}, list(range(30))) for i in range(10)))
    )
    result = await call(
        make_server(settings, prometheus),
        "query_metrics",
        {"template": "p99_latency", "service": "order-service"},
    )
    content = result.structured_content
    assert content is not None
    assert content["truncated"] is True
    assert 0 < len(content["series"]) < 10


def test_a_broken_topology_file_stops_startup(tmp_path: Any, prometheus: FakePrometheus) -> None:
    path = tmp_path / "topology.yaml"
    path.write_text("nodes:\n  a: {kind: service, description: d, consumes: [t]}\n")
    with pytest.raises(ValueError, match="nothing produces"):
        make_server(Settings(topology_file=str(path)), prometheus)


@pytest.fixture
def http_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("TOPOLOGY_FILE", str(TOPOLOGY_FILE))
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "mcp-observability:8087")
    return TestClient(create_app(), base_url="http://mcp-observability:8087")


RPC_HEADERS = {"Accept": "application/json, text/event-stream"}


def test_http_health(http_client: TestClient) -> None:
    with http_client as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "UP"}


def test_http_tool_call_round_trip(http_client: TestClient) -> None:
    with http_client as client:
        response = client.post(
            "/mcp",
            headers=RPC_HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_service_topology", "arguments": {}},
            },
        )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["tool_call_id"].startswith("tc_")


def test_http_rejects_unknown_host_headers(http_client: TestClient) -> None:
    # DNS rebinding protection: a browser tricked into calling the server sends its own host.
    with http_client as client:
        response = client.post(
            "/mcp",
            headers={**RPC_HEADERS, "Host": "evil.example"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
    assert response.status_code == 421


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        # Toxiproxy's logs would give the injected fault away; this server's are its own.
        ("search_logs", {"source": "toxiproxy"}, "Input should be"),
        ("search_logs", {"source": "mcp-observability"}, "Input should be"),
        ("search_logs", {"source": "redis", "contains": "a\nb"}, "should match pattern"),
        ("search_logs", {"source": "redis", "limit": 500}, "less than or equal to 100"),
        ("get_trace", {"trace_id": "not-hex"}, "should match pattern"),
        ("get_trace", {"trace_id": "a" * 33}, "should match pattern"),
        ("find_slow_spans", {"service": "order-service", "min_duration_ms": 0}, "greater than"),
        ("get_recent_deploys", {"hours": 1000}, "less than or equal to 168"),
        ("search_runbooks", {"query": "db"}, "at least 3 characters"),
        ("search_runbooks", {"query": "x" * 301}, "at most 300 characters"),
        ("search_runbooks", {"query": "redis\x1bdown"}, "should match pattern"),
        ("search_runbooks", {"query": "redis down", "limit": 6}, "less than or equal to 5"),
    ],
)
async def test_new_tools_refuse_anything_outside_their_schema(
    settings: Settings,
    prometheus: FakePrometheus,
    tool: str,
    arguments: dict[str, Any],
    message: str,
) -> None:
    result = await call(make_server(settings, prometheus), tool, arguments)
    assert result.is_error
    assert message in text(result)
    assert prometheus.requests == []


async def test_search_logs_through_the_server(settings: Settings, http: FakeHttp) -> None:
    http.routes["/loki/api/v1/query_range"] = lambda _: httpx.Response(
        200,
        json={
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [
                    {
                        "stream": {"detected_level": "error"},
                        "values": [["1797285925000000000", "login for a@b.io password=pw1 failed"]],
                    }
                ],
            },
        },
    )
    http.routes["/loki/api/v1/query"] = lambda _: httpx.Response(
        200, json={"status": "success", "data": {"resultType": "vector", "result": []}}
    )
    server = create_server(settings, transport=http.transport(), now=lambda: NOW)
    result = await call(server, "search_logs", {"source": "order-service", "level": "error"})
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    # Log lines are untrusted data: they are redacted like every other result.
    assert content["entries"][0]["message"] == "login for [EMAIL] password=[REDACTED] failed"
    assert http.requests[0].url.host == "localhost"


async def test_search_runbooks_through_the_server(
    settings: Settings, http: FakeHttp, postgres: PostgresContainer
) -> None:
    db = database(postgres)
    await index(
        database(postgres, "runbook_indexer", INDEXER_PASSWORD), HashingEmbedder(), RUNBOOKS
    )
    configured = settings.model_copy(
        update={"db_host": db.host, "db_port": db.port, "db_password": db.password}
    )
    server = create_server(configured, transport=http.transport(), now=lambda: NOW)
    result = await call(
        server, "search_runbooks", {"query": "payments.dlq dead-lettered", "limit": 1}
    )
    assert not result.is_error, text(result)
    content = result.structured_content
    assert content is not None
    assert content["model"] == "hashing-v1/768"
    assert [hit["runbook"] for hit in content["hits"]] == ["poison_message"]
    assert content["tool_call_id"].startswith("tc_")


async def test_search_runbooks_reports_gemini_rate_limits(
    settings: Settings, http: FakeHttp
) -> None:
    http.routes["/v1beta/models/"] = lambda _: httpx.Response(
        429, headers={"Retry-After": "30"}, json={"error": {"message": "quota exceeded"}}
    )
    gemini = settings.model_copy(update={"embedding_provider": "gemini", "gemini_api_key": "k"})
    server = create_server(gemini, transport=http.transport(), now=lambda: NOW)
    result = await call(server, "search_runbooks", {"query": "redis down"})
    assert result.is_error
    # Reported at once: the 30 s wait doesn't fit in a tool call.
    assert "(HTTP 429): quota exceeded (attempt 1 of 2); try again in 30s" in text(result)
    assert len(http.requests) == 1
