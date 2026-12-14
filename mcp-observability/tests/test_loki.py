import json
from typing import Any

import httpx
import pytest

from mcp_observability.errors import ToolCallError
from mcp_observability.http_json import Backend
from mcp_observability.loki import (
    MAX_MESSAGE_CHARS,
    MAX_STACK_LINES,
    LogLevel,
    LogSearchResult,
    LogSource,
    build_logql,
    make_search_logs,
    parse_entry,
)
from mcp_observability.toolkit import ToolFn

from conftest import NOW, FakeHttp

TS = str(int(NOW.timestamp() * 1e9))


def streams(*streams: tuple[dict[str, str], list[tuple[str, str]]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [{"stream": labels, "values": values} for labels, values in streams],
        },
    }


def count(n: int | None) -> dict[str, Any]:
    result = [] if n is None else [{"metric": {}, "value": [NOW.timestamp(), str(n)]}]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def tool(http: FakeHttp) -> ToolFn:
    return make_search_logs(Backend("Loki", "http://loki:3100", 2, http.transport()), lambda: NOW)


@pytest.mark.parametrize(
    ("level", "contains", "expected"),
    [
        (None, None, '{service_name="order-service"}'),
        (
            LogLevel.WARN,
            None,
            '{service_name="order-service"} | detected_level=~"warn|error|critical|fatal"',
        ),
        (
            LogLevel.ERROR,
            "timeout",
            '{service_name="order-service"} |~ "(?i)timeout"'
            ' | detected_level=~"error|critical|fatal"',
        ),
    ],
)
def test_builds_logql(level: LogLevel | None, contains: str | None, expected: str) -> None:
    assert build_logql(LogSource.ORDER, level, contains) == expected


@pytest.mark.parametrize(
    ("contains", "literal"),
    [
        ('say "hi"', '(?i)say \\"hi\\"'),
        ("a.b*c", "(?i)a\\\\.b\\\\*c"),
        ("x} | json", "(?i)x\\\\} \\\\| json"),
        ("back\\slash", "(?i)back\\\\\\\\slash"),
    ],
)
def test_contains_text_stays_a_literal(contains: str, literal: str) -> None:
    # Whatever the text, it ends up inside one quoted, regex-escaped string.
    query = build_logql(LogSource.ORDER, None, contains)
    assert query == f'{{service_name="order-service"}} |~ "{literal}"'


def test_parses_a_json_line() -> None:
    line = json.dumps(
        {
            "@timestamp": "x",
            "level": "ERROR",
            "logger_name": "dev.faultline.Payments",
            "message": "charge failed",
            "trace_id": "ab" * 16,
            "order_id": "o-1",
            "attempt": 3,
            "nested": {"a": [1, 2]},
            "stack_trace": "\n".join(f"at frame{i}" for i in range(30)),
        }
    )
    entry = parse_entry(TS, line, {"detected_level": "error"})
    assert entry.time == "2026-12-14T12:00:00.000+00:00"
    assert entry.level == "error"
    assert entry.message == "charge failed"
    assert entry.logger == "dev.faultline.Payments"
    assert entry.trace_id == "ab" * 16
    assert entry.fields == {"order_id": "o-1", "attempt": 3, "nested": '{"a": [1, 2]}'}
    assert entry.stack_trace is not None
    assert entry.stack_trace.count("\n") == MAX_STACK_LINES
    assert entry.stack_trace.endswith("[10 more lines]")


def test_keeps_a_plain_line_as_text_and_prefers_loki_metadata() -> None:
    entry = parse_entry(TS, "x" * 5000, {"detected_level": "unknown", "trace_id": "t1"})
    assert entry.level == "unknown"
    assert entry.trace_id == "t1"
    assert len(entry.message) < 5000
    assert entry.message.startswith("x" * MAX_MESSAGE_CHARS)
    assert entry.message.endswith(f"[{5000 - MAX_MESSAGE_CHARS} more chars]")
    assert entry.logger is None


async def test_search_merges_streams_newest_first_and_counts(http: FakeHttp) -> None:
    older, newer, newest = (str(int(TS) - n * 10**9) for n in (30, 20, 10))
    http.routes["/loki/api/v1/query_range"] = lambda _: httpx.Response(
        200,
        json=streams(
            ({"detected_level": "info"}, [(newer, "b"), (older, "a")]),
            ({"detected_level": "error"}, [(newest, "c")]),
        ),
    )
    http.routes["/loki/api/v1/query"] = lambda _: httpx.Response(200, json=count(57))
    result = await tool(http)(
        source=LogSource.PAYMENT, level=None, contains="pay", minutes=5, limit=2
    )
    assert isinstance(result, LogSearchResult)
    assert [e.message for e in result.entries] == ["c", "b"]
    assert result.matched == 57
    (search,) = http.params("/loki/api/v1/query_range")
    assert search["query"] == result.logql
    assert search["direction"] == "backward"
    assert search["limit"] == "2"
    assert int(search["end"]) - int(search["start"]) == 5 * 60 * 10**9
    (counted,) = http.params("/loki/api/v1/query")
    assert counted["query"] == f"sum(count_over_time({result.logql} [5m]))"


async def test_nothing_matched(http: FakeHttp) -> None:
    http.routes["/loki/api/v1/query_range"] = lambda _: httpx.Response(200, json=streams())
    http.routes["/loki/api/v1/query"] = lambda _: httpx.Response(200, json=count(None))
    result = await tool(http)(
        source=LogSource.REDIS, minutes=15, limit=30, level=None, contains=None
    )
    assert isinstance(result, LogSearchResult)
    assert (result.matched, result.entries) == (0, [])


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(400, text="parse error : syntax error"), "HTTP 400\\): parse error"),
        (httpx.Response(200, json={"status": "error"}), "without success"),
        (httpx.Response(200, json=count(1)), "returned 'vector', expected streams"),
    ],
)
async def test_bad_answers_are_tool_errors(
    http: FakeHttp, response: httpx.Response, message: str
) -> None:
    http.routes["/loki"] = lambda _: response
    with pytest.raises(ToolCallError, match=message):
        await tool(http)(source=LogSource.ORDER, minutes=15, limit=30, level=None, contains=None)


def test_a_short_stack_trace_is_kept_whole() -> None:
    line = json.dumps({"message": "boom", "stack_trace": "Error: boom\n  at a\n  at b"})
    entry = parse_entry(TS, line, {})
    assert entry.stack_trace == "Error: boom\n  at a\n  at b"
    assert entry.level == "unknown"
