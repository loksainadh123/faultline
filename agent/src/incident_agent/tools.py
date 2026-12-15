"""The agent's view of the observability tools: list them, call one, get text back.

`ToolBackend` is the seam the loop depends on. `McpTools` talks to the MCP tool
server; tests use an in-process server, and Phase 6's replay mode plugs in here too.
"""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent

from incident_agent.llm.base import ToolSpec
from incident_agent.llm.schema import inline_refs

# How the tool server appends the id to an error result's text.
_ERROR_ID = re.compile(r"^tool_call_id: (tc_[0-9a-f]+)$", re.MULTILINE)
# The SDK's message when the server answered with an HTTP error status instead of
# JSON-RPC (a 503 from the concurrency cap, a proxy error); the status itself is lost.
_HTTP_ERROR = "Server returned an error response"


@dataclass(frozen=True)
class ToolOutcome:
    # Empty when the call never reached a tool (the server was unreachable).
    tool_call_id: str
    content: str
    is_error: bool = False


class ToolBackend(Protocol):
    async def list_tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome: ...


class McpTools:
    """Opens a fresh client per request: no idle keep-alive connection is held against
    the server's concurrency cap, and a restarted server needs no reconnect logic."""

    def __init__(
        self,
        target: str | MCPServer,
        *,
        timeout_s: float,
        max_attempts: int = 3,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._target = target
        self._timeout_s = timeout_s
        self._max_attempts = max_attempts
        self._sleep = sleep

    async def list_tools(self) -> list[ToolSpec]:
        async def run(client: Client) -> list[ToolSpec]:
            result = await client.list_tools()
            return [
                ToolSpec(
                    name=tool.name,
                    description=tool.description or tool.title or tool.name,
                    parameters=inline_refs(tool.input_schema),
                )
                for tool in result.tools
            ]

        return await self._with_retries(run)

    async def call(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        async def run(client: Client) -> CallToolResult:
            return await client.call_tool(name, dict(arguments))

        try:
            result = await self._with_retries(run)
        except ToolServerError as exc:
            return ToolOutcome("", str(exc), is_error=True)
        except MCPError as exc:
            return ToolOutcome("", f"the tool call was rejected: {exc.error.message}", True)
        return outcome_of(result)

    async def _with_retries[T](self, run: Callable[[Client], Awaitable[T]]) -> T:
        # Retrying is safe because every tool is read-only.
        for attempt in range(1, self._max_attempts + 1):
            try:
                async with Client(self._target, read_timeout_seconds=self._timeout_s) as client:
                    return await run(client)
            except Exception as exc:
                # Sorted below: the server's own answer is final, anything else retried.
                answer = _json_rpc_answer(exc)
                if answer is not None:
                    raise answer from None
                if attempt == self._max_attempts:
                    raise ToolServerError(
                        f"the tool server could not be reached ({_describe(exc)}) "
                        f"after {attempt} attempts"
                    ) from None
                await self._sleep(float(2 ** (attempt - 1)))
        raise AssertionError("unreachable")  # pragma: no cover


class ToolServerError(Exception):
    """The tool server stayed unreachable or busy through every attempt."""


def outcome_of(result: CallToolResult) -> ToolOutcome:
    texts = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
    if result.is_error:
        match = _ERROR_ID.search(texts)
        message = _ERROR_ID.sub("", texts).strip()
        return ToolOutcome(match.group(1) if match else "", message, is_error=True)
    structured = result.structured_content
    if isinstance(structured, dict):
        content = json.dumps(structured, ensure_ascii=False, separators=(",", ":"))
        return ToolOutcome(str(structured.get("tool_call_id", "")), content)
    return ToolOutcome("", texts)


def _leaves(exc: BaseException) -> Iterator[BaseException]:
    # The SDK runs each connection in a task group, so errors arrive wrapped (and nested).
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            yield from _leaves(inner)
    else:
        yield exc


def _json_rpc_answer(exc: BaseException) -> MCPError | None:
    """The server's own JSON-RPC error, if it sent one: retrying would get it again."""
    for leaf in _leaves(exc):
        if isinstance(leaf, MCPError) and leaf.error.message != _HTTP_ERROR:
            return leaf
    return None


def _describe(exc: BaseException) -> str:
    leaf = next(_leaves(exc))
    return f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
