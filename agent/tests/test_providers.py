import json
from typing import Any

import httpx
import pytest

from incident_agent.llm import DEFAULT_MODELS, make_provider
from incident_agent.llm import anthropic as anthropic_api
from incident_agent.llm import gemini as gemini_api
from incident_agent.llm import ollama as ollama_api
from incident_agent.llm.base import (
    LLMError,
    LLMProvider,
    Message,
    ModelTurn,
    StopReason,
    ToolCall,
    ToolResult,
    ToolResults,
    ToolSpec,
    Usage,
    UserText,
)
from incident_agent.llm.fake import FakeProvider, calls, text
from incident_agent.llm.http import RateLimiter

TOOL = ToolSpec(
    "query_metrics",
    "Query a metric.",
    {"type": "object", "properties": {"service": {"type": "string"}}, "required": ["service"]},
)


class Recorder:
    """Answers every request with the given body and keeps what was sent."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(200, json=self.answer)

        return httpx.MockTransport(handler)

    @property
    def body(self) -> Any:
        return json.loads(self.requests[-1].content)


def build(name: str, recorder: Recorder) -> LLMProvider:
    return make_provider(
        name,  # type: ignore[arg-type]
        model="",
        gemini_api_key="g-key",
        anthropic_api_key="a-key",
        ollama_url="http://ollama.test:11434",
        requests_per_minute=6000,
        timeout_s=5,
        max_output_tokens=2048,
        transport=recorder.transport(),
    )


# --- Gemini --------------------------------------------------------------------------

GEMINI_CALL = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {"text": "thinking out loud", "thought": True},
                    {"text": "Checking. "},
                    {
                        "functionCall": {
                            "name": "query_metrics",
                            "args": {"service": "payment-service"},
                            "id": "call_1",
                        },
                        "thoughtSignature": "c2lnbmF0dXJl",
                    },
                ],
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {
        "promptTokenCount": 148,
        "toolUsePromptTokenCount": 2,
        "candidatesTokenCount": 29,
        "thoughtsTokenCount": 11,
    },
}


async def test_gemini_sends_the_conversation_in_its_format() -> None:
    recorder = Recorder(GEMINI_CALL)
    provider = build("gemini", recorder)
    first = await provider.complete("be careful", [UserText("alert!")], [TOOL])
    call = first.tool_calls[0]
    local = ToolCall("local-0", "query_metrics", {"service": "order-service"})
    history: list[Message] = [
        UserText("alert!"),
        first,
        ToolResults(
            [ToolResult(call, '{"value": 0.46}'), ToolResult(local, "boom", True)], "then submit"
        ),
    ]
    await provider.complete("be careful", history, [TOOL])

    request = recorder.requests[-1]
    assert request.url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert request.headers["x-goog-api-key"] == "g-key"
    assert recorder.body == {
        "systemInstruction": {"parts": [{"text": "be careful"}]},
        "contents": [
            {"role": "user", "parts": [{"text": "alert!"}]},
            # Replayed exactly, thought signature included.
            GEMINI_CALL["candidates"][0]["content"],  # type: ignore[index]
            {
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": "query_metrics",
                            "response": {"content": '{"value": 0.46}'},
                            "id": "call_1",
                        }
                    },
                    # A made-up id is never sent to Gemini.
                    {"functionResponse": {"name": "query_metrics", "response": {"error": "boom"}}},
                    {"text": "then submit"},
                ],
            },
        ],
        "generationConfig": {"maxOutputTokens": 2048},
        "tools": [
            {
                "functionDeclarations": [
                    {
                        "name": "query_metrics",
                        "description": "Query a metric.",
                        "parametersJsonSchema": TOOL.parameters,
                    }
                ]
            }
        ],
    }


async def test_gemini_without_tools_and_with_a_turn_that_has_nothing_to_replay() -> None:
    recorder = Recorder(GEMINI_CALL)
    blocked = ModelTurn("blocked: SAFETY", [], Usage(), StopReason.REFUSED)
    await build("gemini", recorder).complete("s", [UserText("a"), blocked], [])
    assert "tools" not in recorder.body
    assert recorder.body["contents"][1] == {
        "role": "model",
        "parts": [{"text": "blocked: SAFETY"}],
    }


def test_gemini_parses_calls_text_and_usage() -> None:
    turn = gemini_api.parse(GEMINI_CALL)
    assert turn.text == "Checking. "
    assert turn.tool_calls == [ToolCall("call_1", "query_metrics", {"service": "payment-service"})]
    assert turn.usage == Usage(150, 40)
    assert turn.stop is StopReason.TOOL_CALLS


def candidate(finish: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}]}


@pytest.mark.parametrize(
    ("answer", "stop", "text_"),
    [
        (candidate("STOP", [{"text": "done"}]), StopReason.END, "done"),
        (candidate("MAX_TOKENS", [{"text": "cut"}]), StopReason.MAX_TOKENS, "cut"),
        (candidate("SAFETY", []), StopReason.REFUSED, ""),
        (candidate("MALFORMED_FUNCTION_CALL", []), StopReason.OTHER, ""),
        (
            {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}},
            StopReason.REFUSED,
            "blocked: PROHIBITED_CONTENT",
        ),
        ({}, StopReason.REFUSED, "blocked: no candidates"),
    ],
)
def test_gemini_stop_reasons(answer: dict[str, Any], stop: StopReason, text_: str) -> None:
    turn = gemini_api.parse(answer)
    assert (turn.stop, turn.text) == (stop, text_)


def test_gemini_makes_up_an_id_for_a_call_without_one() -> None:
    answer = candidate("STOP", [{"functionCall": {"name": "x"}}])
    assert gemini_api.parse(answer).tool_calls == [ToolCall("local-0", "x", {})]


@pytest.mark.parametrize(
    "answer",
    [
        candidate("STOP", [{"functionCall": {"name": "x", "args": [1]}}]),
        candidate("STOP", [{"functionCall": {"args": {}}}]),
        {"candidates": "nope"},
        {"usageMetadata": {"promptTokenCount": "many"}},
    ],
)
def test_gemini_rejects_an_unexpected_answer(answer: dict[str, Any]) -> None:
    with pytest.raises(LLMError, match="Gemini answered in an unexpected shape"):
        gemini_api.parse(answer)


def test_gemini_needs_a_key() -> None:
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        gemini_api.GeminiProvider(
            "",
            "m",
            limiter=RateLimiter(60),
            timeout_s=1,
            max_output_tokens=1,
        )


# --- Anthropic -------------------------------------------------------------------------

ANTHROPIC_CALL = {
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "Checking."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "query_metrics",
            "input": {"service": "payment-service"},
        },
    ],
    "stop_reason": "tool_use",
    "usage": {
        "input_tokens": 50,
        "cache_creation_input_tokens": 10,
        "cache_read_input_tokens": None,
        "output_tokens": 30,
    },
}


async def test_anthropic_sends_the_conversation_in_its_format() -> None:
    recorder = Recorder(ANTHROPIC_CALL)
    provider = build("anthropic", recorder)
    first = await provider.complete("be careful", [UserText("alert!")], [TOOL])
    history: list[Message] = [
        UserText("alert!"),
        first,
        ToolResults([ToolResult(first.tool_calls[0], "no such service", True)], "then submit"),
        ModelTurn("plain", [], Usage(), StopReason.END),
    ]
    await provider.complete("be careful", history, [])

    request = recorder.requests[0]
    assert request.url == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == "a-key"
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert json.loads(request.content)["tools"] == [
        {"name": "query_metrics", "description": "Query a metric.", "input_schema": TOOL.parameters}
    ]
    assert recorder.body == {
        "model": "claude-opus-5-5",
        "max_tokens": 2048,
        "system": "be careful",
        "messages": [
            {"role": "user", "content": "alert!"},
            {"role": "assistant", "content": ANTHROPIC_CALL["content"]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": "no such service",
                        "is_error": True,
                    },
                    {"type": "text", "text": "then submit"},
                ],
            },
            {"role": "assistant", "content": "plain"},
        ],
    }


def test_anthropic_parses_calls_text_and_usage() -> None:
    turn = anthropic_api.parse(ANTHROPIC_CALL)
    assert turn.text == "Checking."
    assert turn.tool_calls == [ToolCall("toolu_1", "query_metrics", {"service": "payment-service"})]
    assert turn.usage == Usage(60, 30)
    assert turn.stop is StopReason.TOOL_CALLS


def message(reason: str, content: list[dict[str, Any]]) -> dict[str, Any]:
    return {"content": content, "stop_reason": reason, "usage": {}}


TOOL_USE = {"type": "tool_use", "id": "t", "name": "x", "input": {}}


@pytest.mark.parametrize(
    ("answer", "stop"),
    [
        (message("end_turn", [{"type": "text", "text": "done"}]), StopReason.END),
        (message("end_turn", [TOOL_USE]), StopReason.TOOL_CALLS),
        (message("max_tokens", [TOOL_USE]), StopReason.MAX_TOKENS),
        (message("refusal", []), StopReason.REFUSED),
        (message("pause_turn", []), StopReason.OTHER),
    ],
)
def test_anthropic_stop_reasons(answer: dict[str, Any], stop: StopReason) -> None:
    assert anthropic_api.parse(answer).stop is stop


@pytest.mark.parametrize(
    "answer",
    [
        message("tool_use", [{"type": "tool_use", "id": "t", "name": "x", "input": "{}"}]),
        {"stop_reason": "end_turn"},
        {"content": [{"type": "text"}]},
    ],
)
def test_anthropic_rejects_an_unexpected_answer(answer: dict[str, Any]) -> None:
    with pytest.raises(LLMError, match="Anthropic answered in an unexpected shape"):
        anthropic_api.parse(answer)


def test_anthropic_needs_a_key() -> None:
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        anthropic_api.AnthropicProvider(
            "",
            "m",
            limiter=RateLimiter(60),
            timeout_s=1,
            max_output_tokens=1,
        )


# --- Ollama ----------------------------------------------------------------------------

OLLAMA_CALL = {
    "message": {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"function": {"name": "query_metrics", "arguments": {"service": "payment-service"}}}
        ],
    },
    "done_reason": "stop",
    "prompt_eval_count": 169,
    "eval_count": 18,
}


async def test_ollama_sends_the_conversation_in_its_format() -> None:
    recorder = Recorder(OLLAMA_CALL)
    provider = build("ollama", recorder)
    first = await provider.complete("be careful", [UserText("alert!")], [TOOL])
    history: list[Message] = [
        UserText("alert!"),
        first,
        ToolResults([ToolResult(first.tool_calls[0], "0.46")], "then submit"),
        ModelTurn("plain", [], Usage(), StopReason.END),
    ]
    await provider.complete("be careful", history, [])
    assert recorder.requests[-1].url == "http://ollama.test:11434/api/chat"
    assert json.loads(recorder.requests[0].content)["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "query_metrics",
                "description": "Query a metric.",
                "parameters": TOOL.parameters,
            },
        }
    ]
    assert recorder.body == {
        "model": "llama3.2",
        "messages": [
            {"role": "system", "content": "be careful"},
            {"role": "user", "content": "alert!"},
            OLLAMA_CALL["message"],
            {"role": "tool", "tool_name": "query_metrics", "content": "0.46"},
            {"role": "user", "content": "then submit"},
            {"role": "assistant", "content": "plain"},
        ],
        "stream": False,
        "options": {"num_predict": 2048},
    }


def test_ollama_parses_calls_and_usage() -> None:
    turn = ollama_api.parse(OLLAMA_CALL)
    assert turn.tool_calls == [
        ToolCall("ollama-0", "query_metrics", {"service": "payment-service"})
    ]
    assert turn.usage == Usage(169, 18)
    assert turn.stop is StopReason.TOOL_CALLS


@pytest.mark.parametrize(
    ("reason", "stop"),
    [("stop", StopReason.END), ("length", StopReason.MAX_TOKENS), ("load", StopReason.OTHER)],
)
def test_ollama_stop_reasons(reason: str, stop: StopReason) -> None:
    answer = {"message": {"role": "assistant", "content": "hi"}, "done_reason": reason}
    assert ollama_api.parse(answer).stop is stop


@pytest.mark.parametrize(
    "answer",
    [
        {"message": {"tool_calls": [{"function": {"name": "x", "arguments": "{}"}}]}},
        {"done": True},
    ],
)
def test_ollama_rejects_an_unexpected_answer(answer: dict[str, Any]) -> None:
    with pytest.raises(LLMError, match="Ollama answered in an unexpected shape"):
        ollama_api.parse(answer)


# --- Factory and fake ------------------------------------------------------------------


def test_make_provider_uses_each_providers_default_model() -> None:
    for name, model in DEFAULT_MODELS.items():
        provider = build(name, Recorder({}))
        assert (provider.name, provider.model) == (name, model)


def test_the_fake_provider_is_not_built_from_settings() -> None:
    with pytest.raises(LLMError, match="'fake'"):
        build("fake", Recorder({}))


async def test_fake_provider_plays_its_script_and_records_requests() -> None:
    def cite(messages: Any) -> ModelTurn:
        return text(f"saw {len(messages)} messages")

    fake = FakeProvider([calls(("query_metrics", {"service": "a"})), cite])
    first = await fake.complete("s", [UserText("hi")], [TOOL])
    assert first.tool_calls == [ToolCall("fake-0", "query_metrics", {"service": "a"})]
    second = await fake.complete("s", [UserText("hi"), first], [TOOL])
    assert second.text == "saw 2 messages"
    assert [len(r.messages) for r in fake.requests] == [1, 2]
    with pytest.raises(LLMError, match="exhausted"):
        await fake.complete("s", [], [])


def test_usage_adds_up() -> None:
    assert Usage(1, 2) + Usage(10, 20) == Usage(11, 22)
    assert Usage(1, 2).total == 3
