import asyncio
import json
import logging
import re
from types import SimpleNamespace
from typing import Annotated

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from pydantic import Field

from mcp_observability.errors import ToolCallError
from mcp_observability.redaction import REDACTED
from mcp_observability.toolkit import (
    ToolCallMiddleware,
    ToolFn,
    ToolOutput,
    declared_arguments,
    fit_to_size,
    register,
)

CALL_ID = re.compile(r"^tc_[0-9a-f]{16}$")


class Echo(ToolOutput):
    text: str
    n: int


class Rows(ToolOutput):
    items_field = "rows"
    rows: list[str]


class Blob(ToolOutput):
    blob: str


calls: list[str] = []


async def echo(text: str, n: Annotated[int, Field(ge=1, le=5)] = 1) -> Echo:
    """Echo the text back."""
    calls.append("echo")
    return Echo(text=text, n=n)


async def slow() -> Echo:
    """Never answers in time."""
    await asyncio.sleep(10)
    raise AssertionError("unreachable")


async def fails() -> Echo:
    """Fails in a way the model may see."""
    raise ToolCallError("Prometheus is unreachable (ConnectError)")


async def crashes() -> Echo:
    """Fails with a bug whose details must not leak."""
    raise RuntimeError("internal detail: postgres://u:pw@db")


async def rows(count: int) -> Rows:
    """Returns `count` rows of 100 bytes."""
    return Rows(rows=["x" * 100 for _ in range(count)])


async def blob() -> Blob:
    """Returns one field too big to cut."""
    return Blob(blob="x" * 5000)


TOOLS: list[ToolFn] = [echo, slow, fails, crashes, rows, blob]


@pytest.fixture
def server() -> MCPServer:
    # A server, not a connected client: the client's task group must be entered and
    # left in the same task, which an async fixture's setup and teardown are not.
    server = MCPServer(
        "test",
        middleware=[ToolCallMiddleware({fn.__name__: declared_arguments(fn) for fn in TOOLS})],
    )
    for fn in TOOLS:
        register(server, fn, title=fn.__name__, timeout_s=0.05, max_result_bytes=2048)
    calls.clear()
    return server


async def call(server: MCPServer, name: str, arguments: dict[str, object]) -> CallToolResult:
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


def texts(result: CallToolResult) -> list[str]:
    return [block.text for block in result.content if isinstance(block, TextContent)]


def call_logs(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "mcp_observability.tool_calls"]


async def test_a_successful_call_is_stamped_and_logged_once(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "echo", {"text": "hi", "n": 2})
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert CALL_ID.match(content["tool_call_id"])
    assert content["truncated"] is False
    (record,) = call_logs(caplog)
    assert record.tool_call_id == content["tool_call_id"]  # type: ignore[attr-defined]
    assert record.tool == "echo"  # type: ignore[attr-defined]
    assert record.arguments == {"text": "hi", "n": 2}  # type: ignore[attr-defined]
    assert record.outcome == "ok"  # type: ignore[attr-defined]
    assert record.duration_ms >= 0  # type: ignore[attr-defined]
    assert record.result_bytes > 0  # type: ignore[attr-defined]


async def test_each_call_gets_its_own_id(server: MCPServer) -> None:
    ids = set()
    for _ in range(3):
        result = await call(server, "echo", {"text": "hi"})
        assert result.structured_content is not None
        ids.add(result.structured_content["tool_call_id"])
    assert len(ids) == 3


async def test_results_and_logged_arguments_are_redacted(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "echo", {"text": "login password=hunter2 by a@b.io"})
    assert result.structured_content is not None
    assert result.structured_content["text"] == f"login password={REDACTED} by [EMAIL]"
    # The text block the model reads is the same redacted object.
    assert "hunter2" not in json.dumps(texts(result))
    assert "hunter2" not in json.dumps(call_logs(caplog)[0].arguments)  # type: ignore[attr-defined]


async def test_undeclared_arguments_are_rejected_before_the_tool_runs(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "echo", {"text": "hi", "promql": "up"})
    assert result.is_error
    assert texts(result)[0] == "unknown argument(s) ['promql'] for tool echo"
    assert CALL_ID.match(texts(result)[1].removeprefix("tool_call_id: "))
    assert calls == []
    assert call_logs(caplog)[0].outcome == "error"  # type: ignore[attr-defined]


async def test_invalid_arguments_get_an_id_too(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "echo", {"text": "hi", "n": 9})
    assert result.is_error
    assert "less than or equal to 5" in texts(result)[0]
    logged = call_logs(caplog)[0]
    assert texts(result)[-1] == f"tool_call_id: {logged.tool_call_id}"  # type: ignore[attr-defined]
    assert calls == []


async def test_a_slow_tool_is_cut_off(server: MCPServer) -> None:
    result = await call(server, "slow", {})
    assert result.is_error
    assert "timed out after 0.05s" in texts(result)[0]


async def test_a_tool_failure_shows_its_message(server: MCPServer) -> None:
    result = await call(server, "fails", {})
    assert result.is_error
    assert "Prometheus is unreachable (ConnectError)" in texts(result)[0]


async def test_a_crash_hides_its_details(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "crashes", {})
    assert result.is_error
    assert "internal detail" not in json.dumps(texts(result))
    assert call_logs(caplog)[0].outcome == "error"  # type: ignore[attr-defined]


async def test_an_oversized_result_is_cut_and_flagged(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "rows", {"count": 100})
    assert not result.is_error
    content = result.structured_content
    assert content is not None
    assert content["truncated"] is True
    assert 0 < len(content["rows"]) < 100
    assert call_logs(caplog)[0].truncated is True  # type: ignore[attr-defined]


async def test_tools_are_advertised_read_only(server: MCPServer) -> None:
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {fn.__name__ for fn in TOOLS}
    annotations = tools["echo"].annotations
    assert annotations is not None
    assert annotations.read_only_hint is True
    assert annotations.destructive_hint is False
    assert annotations.idempotent_hint is True
    assert tools["echo"].description == "Echo the text back."
    assert tools["echo"].input_schema["properties"]["n"]["maximum"] == 5
    assert tools["echo"].output_schema is not None


def test_fit_to_size_keeps_the_longest_prefix_that_fits() -> None:
    output = Rows(rows=[str(i) * 50 for i in range(10)])
    fitted = fit_to_size(output, 400)
    assert isinstance(fitted, Rows)
    assert fitted.truncated
    assert fitted.rows == output.rows[: len(fitted.rows)]
    assert len(fitted.model_dump_json()) <= 400
    one_more = fitted.model_copy(update={"rows": output.rows[: len(fitted.rows) + 1]})
    assert len(one_more.model_dump_json()) > 400


def test_fit_to_size_leaves_small_results_alone() -> None:
    output = Rows(rows=["a", "b"])
    assert fit_to_size(output, 1024) is output


@pytest.mark.parametrize(
    "output",
    [Blob(blob="x" * 2000), Rows(rows=[], tool_call_id="x" * 2000)],
    ids=["nothing to cut", "too big even when empty"],
)
def test_fit_to_size_fails_when_cutting_cannot_help(output: ToolOutput) -> None:
    with pytest.raises(ToolCallError, match="larger than 1024 bytes"):
        fit_to_size(output, 1024)


async def test_a_result_that_cannot_be_cut_is_an_error(server: MCPServer) -> None:
    result = await call(server, "blob", {})
    assert result.is_error
    assert "larger than 2048 bytes; narrow the query" in texts(result)[0]


async def test_an_unknown_tool_is_an_error_with_an_id(
    server: MCPServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    result = await call(server, "no_such_tool", {})
    assert result.is_error
    assert "Unknown tool: no_such_tool" in texts(result)[0]
    assert call_logs(caplog)[0].tool == "no_such_tool"  # type: ignore[attr-defined]


async def test_a_protocol_error_is_logged_and_passed_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The SDK raises (rather than returns an error result) for malformed requests.
    caplog.set_level(logging.INFO)
    middleware = ToolCallMiddleware({})
    ctx = SimpleNamespace(method="tools/call", params={"arguments": {}})

    async def sdk(_: object) -> dict[str, object]:
        raise MCPError(code=-32602, message="Invalid params")

    with pytest.raises(MCPError):
        await middleware(ctx, sdk)  # type: ignore[arg-type]
    (record,) = call_logs(caplog)
    assert record.outcome == "exception"  # type: ignore[attr-defined]


async def test_malformed_arguments_are_left_to_the_sdk_but_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    middleware = ToolCallMiddleware({"echo": frozenset({"text"})})
    ctx = SimpleNamespace(method="tools/call", params={"name": "echo", "arguments": ["x"]})

    async def sdk(_: object) -> dict[str, object]:
        return {"content": [{"type": "text", "text": "Invalid params"}], "isError": True}

    result = await middleware(ctx, sdk)  # type: ignore[arg-type]
    assert isinstance(result, dict)
    assert result["content"][-1]["text"].startswith("tool_call_id: tc_")
    assert call_logs(caplog)[0].arguments == {}  # type: ignore[attr-defined]


async def test_other_requests_pass_straight_through() -> None:
    middleware = ToolCallMiddleware({})
    ctx = SimpleNamespace(method="tools/list", params=None)

    async def sdk(_: object) -> dict[str, object]:
        return {"tools": []}

    assert await middleware(ctx, sdk) == {"tools": []}  # type: ignore[arg-type]
