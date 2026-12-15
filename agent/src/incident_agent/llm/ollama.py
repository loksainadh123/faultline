"""Ollama's /api/chat over plain HTTP, with tools: a fully local model.

Never required on this machine (the default provider is Gemini); it is here so the
agent can run with no API at all. Wire format: tools in OpenAI's function format,
calls in `message.tool_calls` with arguments as an object and no id, and results
back as `tool` messages naming the tool.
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

DEFAULT_URL = "http://host.docker.internal:11434"
DEFAULT_MODEL = "llama3.2"


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        limiter: RateLimiter,
        timeout_s: float,
        max_output_tokens: int,
        policy: RetryPolicy = DEFAULT_POLICY,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep | None = None,
    ) -> None:
        self.model = model
        self._max_output_tokens = max_output_tokens
        extra = {} if sleep is None else {"sleep": sleep}
        self._poster = JsonPoster(
            "Ollama",
            base_url,
            {},
            timeout_s=timeout_s,
            limiter=limiter,
            policy=policy,
            transport=transport,
            **extra,
        )

    async def complete(
        self, system: str, messages: Sequence[Message], tools: Sequence[ToolSpec]
    ) -> ModelTurn:
        chat: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for message in messages:
            chat += _messages(message)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": chat,
            "stream": False,
            "options": {"num_predict": self._max_output_tokens},
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        return parse(await self._poster.post("/api/chat", body))


def _messages(message: Message) -> list[dict[str, Any]]:
    if isinstance(message, UserText):
        return [{"role": "user", "content": message.text}]
    if isinstance(message, ToolResults):
        turns: list[dict[str, Any]] = [
            {"role": "tool", "tool_name": r.call.name, "content": r.content}
            for r in message.results
        ]
        if message.text:
            turns.append({"role": "user", "content": message.text})
        return turns
    if message.raw is not None:
        return [dict(message.raw)]
    return [{"role": "assistant", "content": message.text}]


def parse(answer: Any) -> ModelTurn:
    try:
        message = answer["message"]
        calls: list[ToolCall] = []
        for i, call in enumerate(message.get("tool_calls") or []):
            function = call["function"]
            arguments = function.get("arguments") or {}
            if not isinstance(arguments, dict):
                raise TypeError("tool arguments are not an object")
            calls.append(ToolCall(f"ollama-{i}", str(function["name"]), arguments))
        usage = Usage(int(answer.get("prompt_eval_count", 0)), int(answer.get("eval_count", 0)))
        text = str(message.get("content") or "")
        reason = str(answer.get("done_reason", ""))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise LLMError(f"Ollama answered in an unexpected shape ({exc})") from None
    if reason == "length":
        stop = StopReason.MAX_TOKENS
    elif calls:
        stop = StopReason.TOOL_CALLS
    elif reason == "stop":
        stop = StopReason.END
    else:
        stop = StopReason.OTHER
    return ModelTurn(text, calls, usage, stop, raw=message)
