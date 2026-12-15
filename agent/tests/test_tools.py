import json
from enum import StrEnum
from types import TracebackType
from typing import Any, Self

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from incident_agent import tools as tools_module
from incident_agent.tools import McpTools, ToolOutcome, outcome_of


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


class Paint(BaseModel):
    tool_call_id: str
    color: Color
    note: str


def make_server() -> MCPServer:
    server = MCPServer("test-tools")

    async def paint(color: Color, coats: int = 1) -> Paint:
        """Paints in one color."""
        # The real tool server stamps the id in its wrapper; this stands in for it.
        return Paint(tool_call_id="tc_00000000000000aa", color=color, note=f"{coats} coat(s)")

    async def broken() -> Paint:
        """Always fails."""
        raise ToolError("the backend is down")

    server.add_tool(paint, name="paint")
    server.add_tool(broken, name="broken")
    return server


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


async def test_lists_tools_with_their_schemas_inlined() -> None:
    specs = {spec.name: spec for spec in await McpTools(make_server(), timeout_s=5).list_tools()}
    assert set(specs) == {"paint", "broken"}
    paint = specs["paint"]
    assert paint.description == "Paints in one color."
    assert "$ref" not in json.dumps(paint.parameters)
    assert paint.parameters["properties"]["color"]["enum"] == ["red", "blue"]


async def test_a_call_returns_the_structured_result_and_its_id() -> None:
    outcome = await McpTools(make_server(), timeout_s=5).call("paint", {"color": "red"})
    assert outcome.tool_call_id == "tc_00000000000000aa"
    assert not outcome.is_error
    assert json.loads(outcome.content) == {
        "tool_call_id": "tc_00000000000000aa",
        "color": "red",
        "note": "1 coat(s)",
    }


async def test_a_failing_tool_returns_an_error_outcome() -> None:
    outcome = await McpTools(make_server(), timeout_s=5).call("broken", {})
    assert outcome == ToolOutcome("", "Error executing tool broken: the backend is down", True)


async def test_invalid_arguments_come_back_as_an_error_not_an_exception() -> None:
    outcome = await McpTools(make_server(), timeout_s=5).call("paint", {"color": "green"})
    assert outcome.is_error
    assert "color" in outcome.content


def test_an_error_result_gives_up_the_id_the_server_appended() -> None:
    result = CallToolResult(
        content=[
            TextContent(type="text", text="timed out after 10s"),
            TextContent(type="text", text="tool_call_id: tc_0123456789abcdef"),
        ],
        is_error=True,
    )
    assert outcome_of(result) == ToolOutcome("tc_0123456789abcdef", "timed out after 10s", True)


def test_a_result_without_structured_content_is_passed_on_as_text() -> None:
    result = CallToolResult(content=[TextContent(type="text", text="just text")])
    assert outcome_of(result) == ToolOutcome("", "just text")


class ScriptedClient:
    """Stands in for mcp.Client: each connection raises the next scripted error."""

    errors: list[BaseException | None] = []
    connections = 0

    def __init__(self, target: object, *, read_timeout_seconds: float) -> None:
        pass

    async def __aenter__(self) -> Self:
        ScriptedClient.connections += 1
        error = ScriptedClient.errors.pop(0)
        if error is not None:
            raise error
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        return None

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        return CallToolResult(content=[], structured_content={"tool_call_id": "tc_1", "ok": True})


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> type[ScriptedClient]:
    monkeypatch.setattr(tools_module, "Client", ScriptedClient)
    ScriptedClient.connections = 0
    return ScriptedClient


def http_error() -> BaseException:
    # What the SDK raises for an HTTP 503: an MCPError, nested in task-group groups.
    inner = MCPError(-32603, "Server returned an error response")
    return ExceptionGroup("tg", [ExceptionGroup("tg", [inner])])


async def test_retries_a_busy_or_unreachable_server(scripted: type[ScriptedClient]) -> None:
    scripted.errors = [http_error(), ExceptionGroup("tg", [ConnectionError("refused")]), None]
    sleeps = Sleeps()
    outcome = await McpTools("http://mcp/mcp", timeout_s=5, sleep=sleeps).call("t", {})
    assert outcome == ToolOutcome("tc_1", '{"tool_call_id":"tc_1","ok":true}')
    assert sleeps.calls == [1.0, 2.0]


async def test_gives_up_after_the_last_attempt(scripted: type[ScriptedClient]) -> None:
    scripted.errors = [http_error(), http_error(), http_error()]
    sleeps = Sleeps()
    outcome = await McpTools("http://mcp/mcp", timeout_s=5, sleep=sleeps).call("t", {})
    assert outcome == ToolOutcome(
        "",
        "the tool server could not be reached (MCPError: Server returned an error response) "
        "after 3 attempts",
        is_error=True,
    )
    assert scripted.connections == 3


async def test_does_not_retry_the_servers_own_answer(scripted: type[ScriptedClient]) -> None:
    scripted.errors = [ExceptionGroup("tg", [MCPError(-32602, "Unknown tool: nope")])]
    outcome = await McpTools("http://mcp/mcp", timeout_s=5, sleep=Sleeps()).call("nope", {})
    assert outcome == ToolOutcome("", "the tool call was rejected: Unknown tool: nope", True)
    assert scripted.connections == 1


async def test_listing_tools_raises_when_the_server_stays_down(
    scripted: type[ScriptedClient],
) -> None:
    scripted.errors = [TimeoutError(), TimeoutError()]
    backend = McpTools("http://mcp/mcp", timeout_s=5, max_attempts=2, sleep=Sleeps())
    with pytest.raises(tools_module.ToolServerError, match=r"\(TimeoutError\) after 2 attempts"):
        await backend.list_tools()
