"""Gemini's generateContent API over plain HTTP, with function calling.

Wire format, checked against the live API (gemini-3.5-flash-lite):
- tools go in `functionDeclarations` with a full JSON Schema in `parametersJsonSchema`;
- a function call comes back as a `functionCall` part with an `id`, and its result
  goes back as a `functionResponse` part in a `user` turn (role "function" is a 400);
- every function call carries a `thoughtSignature` that must be sent back with it,
  or the next request is a 400. So model turns are replayed exactly as received.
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

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Ids made up here, for calls Gemini returned without one; never sent back to Gemini.
_LOCAL_ID = "local-"

_REFUSED = {
    "SAFETY",
    "RECITATION",
    "BLOCKLIST",
    "PROHIBITED_CONTENT",
    "SPII",
    "LANGUAGE",
}


class GeminiProvider:
    name = "gemini"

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
            raise LLMError("the gemini provider needs GEMINI_API_KEY")
        self.model = model
        self._max_output_tokens = max_output_tokens
        extra = {} if sleep is None else {"sleep": sleep}
        self._poster = JsonPoster(
            "Gemini",
            BASE_URL,
            {"x-goog-api-key": api_key},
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
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [_content(m) for m in messages],
            "generationConfig": {"maxOutputTokens": self._max_output_tokens},
        }
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parametersJsonSchema": t.parameters,
                        }
                        for t in tools
                    ]
                }
            ]
        answer = await self._poster.post(f"/models/{self.model}:generateContent", body)
        return parse(answer)


def _content(message: Message) -> dict[str, Any]:
    if isinstance(message, UserText):
        return {"role": "user", "parts": [{"text": message.text}]}
    if isinstance(message, ToolResults):
        parts = [_function_response(r.call, r.content, r.is_error) for r in message.results]
        if message.text:
            parts.append({"text": message.text})
        return {"role": "user", "parts": parts}
    if message.raw is not None:
        return dict(message.raw)
    # A turn with nothing to replay (blocked by a filter): say so rather than send nothing.
    return {"role": "model", "parts": [{"text": message.text or "(no answer)"}]}


def _function_response(call: ToolCall, content: str, is_error: bool) -> dict[str, Any]:
    response: dict[str, Any] = {
        "name": call.name,
        "response": {"error": content} if is_error else {"content": content},
    }
    if not call.id.startswith(_LOCAL_ID):
        response["id"] = call.id
    return {"functionResponse": response}


def parse(answer: Any) -> ModelTurn:
    try:
        usage_data = answer.get("usageMetadata", {})
        usage = Usage(
            input_tokens=int(usage_data.get("promptTokenCount", 0))
            + int(usage_data.get("toolUsePromptTokenCount", 0)),
            # Thinking tokens are billed as output.
            output_tokens=int(usage_data.get("candidatesTokenCount", 0))
            + int(usage_data.get("thoughtsTokenCount", 0)),
        )
        candidates = answer.get("candidates") or []
        if not candidates:
            reason = answer.get("promptFeedback", {}).get("blockReason", "no candidates")
            return ModelTurn(f"blocked: {reason}", [], usage, StopReason.REFUSED)
        candidate = candidates[0]
        content = candidate.get("content") or {}
        texts: list[str] = []
        calls: list[ToolCall] = []
        for part in content.get("parts", []):
            if "functionCall" in part:
                fc = part["functionCall"]
                args = fc.get("args") or {}
                if not isinstance(args, dict):
                    raise TypeError("function call arguments are not an object")
                calls.append(
                    ToolCall(fc.get("id") or f"{_LOCAL_ID}{len(calls)}", str(fc["name"]), args)
                )
            elif "text" in part and not part.get("thought"):
                texts.append(str(part["text"]))
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise LLMError(f"Gemini answered in an unexpected shape ({exc})") from None
    finish = str(candidate.get("finishReason", ""))
    if finish in _REFUSED:
        stop = StopReason.REFUSED
    elif finish == "MAX_TOKENS":
        stop = StopReason.MAX_TOKENS
    elif calls:
        stop = StopReason.TOOL_CALLS
    elif finish == "STOP":
        stop = StopReason.END
    else:
        # MALFORMED_FUNCTION_CALL and the like: the loop asks again.
        stop = StopReason.OTHER
    return ModelTurn("".join(texts), calls, usage, stop, raw=content or None)
