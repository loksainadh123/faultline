"""What every tool call goes through, whichever tool it is.

Two layers, because the SDK validates arguments between them:

* `ToolCallMiddleware` sees the raw request before validation. It gives the call
  its `tool_call_id`, rejects arguments the tool does not declare (the SDK would
  silently drop them), writes the one log line per call and puts the id into
  every error message, including the SDK's own validation errors.
* `register` wraps each tool function. Inside the call it enforces the timeout,
  redacts the result, stamps the `tool_call_id` and cuts the result to size.
"""

import asyncio
import functools
import inspect
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from enum import Enum
from typing import Any, ClassVar

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict

from mcp_observability.redaction import redact, redact_text

log = logging.getLogger("mcp_observability.tool_calls")

_current_call_id: ContextVar[str] = ContextVar("tool_call_id", default="")


class ToolOutput(BaseModel):
    """Base of every tool result. Diagnoses cite `tool_call_id` as evidence."""

    model_config = ConfigDict(extra="forbid")

    # Name of the list field that may be shortened to fit the size cap, if any.
    items_field: ClassVar[str | None] = None

    tool_call_id: str = ""
    truncated: bool = False


class ToolCallError(Exception):
    """The call can't be answered (backend down, request out of scope); the message is
    written for the model and safe to show it. Any other exception is hidden by the SDK."""


ToolFn = Callable[..., Awaitable[ToolOutput]]


def new_tool_call_id() -> str:
    return "tc_" + secrets.token_hex(8)


def current_tool_call_id() -> str:
    return _current_call_id.get()


def fit_to_size(output: ToolOutput, max_bytes: int) -> ToolOutput:
    """Drop items from the end of the list field until the JSON form fits `max_bytes`."""
    if _json_size(output) <= max_bytes:
        return output
    field = type(output).items_field
    if field is None:
        raise ToolCallError(f"result is larger than {max_bytes} bytes; narrow the query")
    items = list(getattr(output, field))

    def fits(n: int) -> bool:
        return _json_size(_with(output, field, items[:n])) <= max_bytes

    if not fits(0):
        raise ToolCallError(f"result is larger than {max_bytes} bytes; narrow the query")
    # Size grows with the number of items kept, so binary-search the longest prefix that fits.
    lo, hi = 0, len(items) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(mid):
            lo = mid
        else:
            hi = mid - 1
    return _with(output, field, items[:lo])


def _with(output: ToolOutput, field: str, items: list[Any]) -> ToolOutput:
    return output.model_copy(update={field: items, "truncated": True})


def _json_size(output: ToolOutput) -> int:
    return len(output.model_dump_json().encode())


def register(
    server: MCPServer,
    fn: ToolFn,
    *,
    title: str,
    description: str | None = None,
    timeout_s: float,
    max_result_bytes: int,
) -> None:
    """Add `fn` as a read-only tool; its signature becomes the input schema, its return
    type the output schema and its docstring the description (unless one is given)."""

    @functools.wraps(fn)
    async def run(**kwargs: Any) -> ToolOutput:
        try:
            async with asyncio.timeout(timeout_s):
                output = await fn(**kwargs)
        except TimeoutError:
            raise ToolError(f"timed out after {timeout_s:g}s") from None
        except ToolCallError as exc:
            raise ToolError(str(exc)) from exc
        clean = type(output).model_validate(redact(output.model_dump(mode="json")))
        clean.tool_call_id = current_tool_call_id()
        try:
            return fit_to_size(clean, max_result_bytes)
        except ToolCallError as exc:
            raise ToolError(str(exc)) from exc

    server.add_tool(
        run,
        name=fn.__name__,
        title=title,
        description=description,
        annotations=ToolAnnotations(
            title=title,
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            # Tools read this deployment's own backends, not the open internet.
            open_world_hint=False,
        ),
    )


def declared_arguments(fn: ToolFn) -> frozenset[str]:
    return frozenset(inspect.signature(fn).parameters)


class ToolCallMiddleware:
    """Assigns ids, rejects undeclared arguments and logs every `tools/call`."""

    def __init__(self, declared: Mapping[str, frozenset[str]]) -> None:
        self._declared = declared

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            # Malformed request: let the SDK reject it, but still log it with an id.
            arguments = {}
        call_id = new_tool_call_id()
        token = _current_call_id.set(call_id)
        started = time.perf_counter()
        try:
            unknown = sorted(set(arguments) - self._declared.get(str(name), frozenset(arguments)))
            if unknown:
                result: HandlerResult = _error_result(
                    f"unknown argument(s) {unknown} for tool {name}"
                )
            else:
                result = await call_next(ctx)
        except Exception:
            _log_call(
                call_id,
                name,
                arguments,
                started,
                outcome="exception",
                result_bytes=0,
                truncated=False,
            )
            raise
        finally:
            _current_call_id.reset(token)
        if isinstance(result, BaseModel):
            result = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        is_error = bool(isinstance(result, dict) and result.get("isError"))
        if is_error and isinstance(result, dict):
            result = _stamp_error(result, call_id)
        structured = result.get("structuredContent") if isinstance(result, dict) else None
        _log_call(
            call_id,
            name,
            arguments,
            started,
            outcome="error" if is_error else "ok",
            result_bytes=len(json.dumps(result).encode()),
            truncated=bool(isinstance(structured, dict) and structured.get("truncated")),
        )
        return result


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def _stamp_error(result: dict[str, Any], call_id: str) -> dict[str, Any]:
    """Redact error text (it can echo backend URLs or arguments) and append the call id."""
    content = [
        {**block, "text": redact_text(block["text"])} if block.get("type") == "text" else block
        for block in result.get("content", [])
    ]
    content.append({"type": "text", "text": f"tool_call_id: {call_id}"})
    return {**result, "content": content}


def _log_call(
    call_id: str,
    name: object,
    arguments: Mapping[str, Any],
    started: float,
    *,
    outcome: str,
    result_bytes: int,
    truncated: bool,
) -> None:
    log.info(
        "tool call",
        extra={
            "tool_call_id": call_id,
            "tool": name,
            "arguments": redact(
                {k: v.value if isinstance(v, Enum) else v for k, v in arguments.items()}
            ),
            "outcome": outcome,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "result_bytes": result_bytes,
            "truncated": truncated,
        },
    )
