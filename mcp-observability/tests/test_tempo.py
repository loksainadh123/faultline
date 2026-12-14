import base64
from typing import Any

import httpx
import pytest

from mcp_observability.http_json import Backend
from mcp_observability.tempo import (
    MAX_ATTRIBUTE_CHARS,
    MAX_SLOW_SPANS,
    SlowSpansResult,
    TraceResult,
    build_traceql,
    make_find_slow_spans,
    make_get_trace,
    slow_spans,
    trace_result,
)
from mcp_observability.toolkit import ToolCallError
from mcp_observability.topology import Service

from conftest import NOW, FakeHttp

T0 = 1_800_000_000_000_000_000  # ns


def b64(hex_id: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def attr(key: str, value: Any) -> dict[str, Any]:
    kind = "intValue" if isinstance(value, int) else "stringValue"
    return {"key": key, "value": {kind: value}}


def span(
    span_id: str, parent: str | None, name: str, start_ms: float, end_ms: float, **extra: Any
) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "spanId": b64(span_id),
        "name": name,
        "kind": extra.pop("kind", "SPAN_KIND_SERVER"),
        "startTimeUnixNano": str(T0 + int(start_ms * 1e6)),
        "endTimeUnixNano": str(T0 + int(end_ms * 1e6)),
        "status": extra.pop("status", {}),
        **extra,
    }
    if parent:
        raw["parentSpanId"] = b64(parent)
    return raw


def resource(service: str, *spans: dict[str, Any]) -> dict[str, Any]:
    return {
        # As Tempo returns it: SDK attributes come before service.name.
        "resource": {
            "attributes": [attr("telemetry.sdk.language", "java"), attr("service.name", service)]
        },
        "scopeSpans": [{"scope": {"name": "x"}, "spans": list(spans)}],
    }


TRACE = {
    "resourceSpans": [
        resource(
            "payment-service",
            span(
                "0000000000000002",
                "0000000000000001",
                "http post",
                40,
                340,
                kind="SPAN_KIND_CLIENT",
                status={"code": "STATUS_CODE_ERROR", "message": "Read timed out"},
                attributes=[
                    attr("client.name", "payment-provider-sim"),
                    attr("status", "CLIENT_ERROR"),
                    attr("net.sock.peer.addr", "172.18.0.9"),
                    attr("jdbc.query[0]", "x" * 500),
                ],
                events=[
                    {
                        "name": "exception",
                        "attributes": [
                            attr("exception.type", "java.net.SocketTimeoutException"),
                            attr("exception.message", "Read timed out"),
                        ],
                    }
                ],
            ),
        ),
        resource(
            "order-service",
            span(
                "0000000000000001",
                None,
                "http post /orders",
                0,
                400,
                attributes=[attr("http.status_code", 500)],
            ),
        ),
    ]
}


def test_trace_result_orders_spans_and_keeps_only_useful_attributes() -> None:
    result = trace_result("ab" * 16, TRACE)
    assert result.duration_ms == 400.0
    assert result.services == ["order-service", "payment-service"]
    assert (result.span_count, result.error_span_count) == (2, 1)
    assert result.start == "2027-01-15T08:00:00.000+00:00"
    root, call = result.spans
    assert root.name == "http post /orders"
    assert root.parent_span_id is None
    assert root.attributes == {"http.status_code": "500"}
    assert call.span_id == "0000000000000002"
    assert call.parent_span_id == root.span_id
    assert call.kind == "client"
    assert (call.start_offset_ms, call.duration_ms) == (40.0, 300.0)
    assert call.error
    # The exception event says more than the status message.
    assert call.error_detail == "java.net.SocketTimeoutException: Read timed out"
    assert "net.sock.peer.addr" not in call.attributes
    assert call.attributes["client.name"] == "payment-provider-sim"
    assert len(call.attributes["jdbc.query[0]"]) < 500
    assert call.attributes["jdbc.query[0]"].startswith("x" * MAX_ATTRIBUTE_CHARS)


def test_a_trace_without_spans_is_an_error() -> None:
    with pytest.raises(ToolCallError, match="has no spans"):
        trace_result("ab" * 16, {"resourceSpans": []})


async def test_get_trace_pads_the_id_and_reports_a_missing_trace(http: FakeHttp) -> None:
    get_trace = make_get_trace(Backend("Tempo", "http://tempo:3200", 2, http.transport()))
    http.routes["/api/v2/traces/"] = lambda r: (
        httpx.Response(200, json={"trace": TRACE})
        if r.url.path.endswith("00ab")
        else httpx.Response(404, text="trace not found")
    )
    result = await get_trace(trace_id="AB")
    assert isinstance(result, TraceResult)
    assert result.trace_id == "0" * 30 + "ab"
    with pytest.raises(ToolCallError, match="not found: traces are kept 24 h"):
        await get_trace(trace_id="ff")


def test_traceql_is_built_from_the_arguments() -> None:
    assert build_traceql(Service.PAYMENT, 300, False).startswith(
        '{ resource.service.name = "payment-service" && duration > 300ms } | select(name, kind'
    )
    assert "&& status = error }" in build_traceql(Service.ORDER, 1, True)


def search_span(span_id: str, duration_ms: int, **attributes: str) -> dict[str, Any]:
    return {
        "spanID": span_id,
        "name": "query",
        "startTimeUnixNano": str(T0),
        "durationNanos": str(duration_ms * 1_000_000),
        "attributes": [attr(k, v) for k, v in attributes.items()],
    }


def test_slow_spans_are_sorted_and_nil_attributes_dropped() -> None:
    search = {
        "traces": [
            {
                "traceID": "abc",
                "spanSets": [
                    {
                        "spans": [
                            search_span(
                                "01",
                                350,
                                kind="client",
                                status="error",
                                **{"db.system": "nil", "service.name": "x"},
                            )
                        ]
                    }
                ],
            },
            {
                "traceID": "f" * 32,
                "spanSets": [
                    {
                        "spans": [
                            search_span("02", 900, kind="server", status="unset", uri="/orders")
                        ]
                    }
                ],
            },
        ]
    }
    spans, searched = slow_spans(search)
    assert searched == 2
    assert [s.span_id for s in spans] == ["02", "01"]
    slowest, erroring = spans
    assert slowest.attributes == {"uri": "/orders"}
    assert (slowest.kind, slowest.error) == ("server", False)
    assert erroring.trace_id == "0" * 29 + "abc"
    assert erroring.error
    assert erroring.attributes == {}


def test_slow_spans_keeps_the_slowest_few() -> None:
    spans_ = [search_span(f"{i:02}", i) for i in range(1, 40)]
    spans, _ = slow_spans({"traces": [{"traceID": "a", "spanSets": [{"spans": spans_}]}]})
    assert len(spans) == MAX_SLOW_SPANS
    assert spans[0].duration_ms == 39.0


async def test_find_slow_spans_searches_the_window(http: FakeHttp) -> None:
    http.routes["/api/search"] = lambda _: httpx.Response(200, json={"traces": []})
    find = make_find_slow_spans(
        Backend("Tempo", "http://tempo:3200", 2, http.transport()), lambda: NOW
    )
    result = await find(
        service=Service.INVENTORY, min_duration_ms=250, errors_only=False, minutes=10
    )
    assert isinstance(result, SlowSpansResult)
    assert (result.spans, result.traces_searched) == ([], 0)
    (params,) = http.params("/api/search")
    assert params["q"] == result.traceql
    assert int(params["end"]) - int(params["start"]) == 600
    assert params["end"] == str(int(NOW.timestamp()))


def test_unusual_values_and_resources_are_still_shown() -> None:
    trace = {
        "resourceSpans": [
            {
                "resource": {"attributes": []},
                "scopeSpans": [
                    {
                        "spans": [
                            span(
                                "0000000000000003",
                                None,
                                "work",
                                0,
                                5,
                                kind="SPAN_KIND_INTERNAL",
                                attributes=[
                                    {"key": "uri", "value": {"arrayValue": {"values": []}}}
                                ],
                                events=[{"name": "retry", "attributes": []}],
                            )
                        ]
                    }
                ],
            }
        ]
    }
    (only,) = trace_result("ab" * 16, trace).spans
    assert only.service == "unknown"
    assert only.kind == "internal"
    assert only.error_detail is None
    assert only.attributes == {"uri": "{'arrayValue': {'values': []}}"}
