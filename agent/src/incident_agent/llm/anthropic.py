"""Anthropic's Messages API over plain HTTP, with tool use.

Wire format: tools take a JSON Schema in `input_schema`; the model's tool calls are
`tool_use` content blocks, and results go back as `tool_result` blocks in a user
message. Current models think before answering and their thinking blocks must be
sent back unchanged, so assistant turns are replayed exactly as received. Forcing a
tool call (`tool_choice` "any"/"tool") is rejected by current models, so the agent
asks for its diagnosis in the prompt instead.
"""

from collections.abc import Sequence
from typing import Any

import httpx

from incident_agent.llm.base import (
    LLMError,
    Message,
    ModelTurn,
    StopReason,
    ToolCall,
    ToolResults,
    ToolSpec,
    Usage,
    UserText,
)
from incident_agent.llm.http import DEFAULT_POLICY, JsonPoster, RateLimiter, RetryPolicy, Sleep

BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"
DEFAULT_MODEL = "claude-opus-5-5"


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        limiter: RateLimiter,
        timeout_s: float,
        max_output_tokens: int,
        policy: RetryPolicy = DEFAULT_POLICY,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        if not api_key:
            raise LLMError("the anthropic provider needs ANTHROPIC_API_KEY")
        self.model = model
        self._max_output_tokens = max_output_tokens
        extra = {} if sleep is None else {"sleep": sleep}
        self._poster = JsonPoster(
            "Anthropic",
            BASE_URL,
            {"x-api-key": api_key, "anthropic-version": API_VERSION},
            timeout_s=timeout_s,
            limiter=limiter,
            policy=policy,
            transport=transport,
            **extra,
        )

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_output_tokens,
            "system": system,
            "messages": [_message(m) for m in messages],
        }
        if tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        return parse(await self._poster.post("/v1/messages", body))


def _message(message: Message) -> dict[str, Any]:
    if isinstance(message, UserText):
        return {"role": "user", "content": message.text}
    if isinstance(message, ToolResults):
        content: list[dict[str, Any]] = [
            {
                "type": "tool_result",
                "tool_use_id": r.call.id,
                "content": r.content,
                "is_error": r.is_error,
            }
            for r in message.results
        ]
        # Text after the tool results, in the same user turn.
        if message.text:
            content.append({"type": "text", "text": message.text})
        return {"role": "user", "content": content}
    if message.raw:
        return {"role": "assistant", "content": message.raw}
    return {"role": "assistant", "content": message.text or "(no answer)"}


_STOPS = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSED,
}


def parse(answer: Any) -> ModelTurn:
    try:
        usage_data = answer.get("usage", {})
        usage = Usage(
            # Cached input is still input the model read.
            input_tokens=int(usage_data.get("input_tokens", 0))
            + int(usage_data.get("cache_creation_input_tokens") or 0)
            + int(usage_data.get("cache_read_input_tokens") or 0),
            output_tokens=int(usage_data.get("output_tokens", 0)),
        )
        blocks = answer["content"]
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in blocks:
            if block.get("type") == "text":
                texts.append(str(block["text"]))
            elif block.get("type") == "tool_use":
                arguments = block.get("input") or {}
                if not isinstance(arguments, dict):
                    raise TypeError("tool input is not an object")
                calls.append(ToolCall(str(block["id"]), str(block["name"]), arguments))
        reason = str(answer.get("stop_reason", ""))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise LLMError(f"Anthropic answered in an unexpected shape ({exc})") from None
    if reason in _STOPS and not (calls and _STOPS[reason] is StopReason.END):
        stop = _STOPS[reason]
    elif calls:
        stop = StopReason.TOOL_CALLS
    else:
        stop = StopReason.OTHER
    return ModelTurn("".join(texts), calls, usage, stop, raw=blocks)
