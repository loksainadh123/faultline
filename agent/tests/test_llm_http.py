import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from incident_agent.llm.base import LLMError
from incident_agent.llm.http import JsonPoster, RateLimiter, RetryPolicy, retry_delay
from incident_agent.llm.schema import inline_refs

AGENT = Path(__file__).resolve().parents[1]


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def poster(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleeps: Sleeps | None = None,
    policy: RetryPolicy | None = None,
) -> JsonPoster:
    sleeps = sleeps or Sleeps()
    return JsonPoster(
        "Test",
        "https://llm.test",
        {"x-api-key": "header-secret"},
        timeout_s=5,
        # A separate recorder, so limiter waits don't mix with retry delays.
        limiter=RateLimiter(6000, sleep=Sleeps()),
        policy=policy or RetryPolicy(max_attempts=3, max_wait_s=60),
        transport=httpx.MockTransport(handler),
        sleep=sleeps,
    )


def answers(*responses: httpx.Response) -> Callable[[httpx.Request], httpx.Response]:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        return queue.pop(0)

    return handler


async def test_posts_json_with_the_headers_and_returns_the_answer() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    assert await poster(handler).post("/v1/x", {"a": 1}) == {"ok": True}
    assert seen[0].url == "https://llm.test/v1/x"
    assert seen[0].headers["x-api-key"] == "header-secret"
    assert json.loads(seen[0].content) == {"a": 1}


async def test_retries_a_429_after_the_delay_the_provider_asks_for() -> None:
    sleeps = Sleeps()
    handler = answers(
        httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "slow"}}),
        httpx.Response(200, json={"ok": True}),
    )
    assert await poster(handler, sleeps=sleeps).post("/", {}) == {"ok": True}
    assert sleeps.calls == [7.0]


async def test_retries_server_errors_with_exponential_backoff() -> None:
    sleeps = Sleeps()
    handler = answers(httpx.Response(503), httpx.Response(529), httpx.Response(200, json={}))
    await poster(handler, sleeps=sleeps).post("/", {})
    assert sleeps.calls == [1.0, 2.0]


async def test_retries_timeouts_and_connection_errors() -> None:
    errors: list[Exception] = [
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("refused"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if errors:
            raise errors.pop(0)
        return httpx.Response(200, json={"ok": 1})

    assert await poster(handler).post("/", {}) == {"ok": 1}


async def test_gives_up_after_the_last_attempt_and_says_when_to_try_again() -> None:
    handler = answers(*[httpx.Response(500, json={"error": {"message": "boom"}})] * 3)
    with pytest.raises(LLMError) as raised:
        await poster(handler).post("/", {})
    assert str(raised.value) == "Test answered HTTP 500: boom (attempt 3 of 3); try again in 4s"


async def test_does_not_wait_longer_than_the_policy_allows() -> None:
    sleeps = Sleeps()
    handler = answers(httpx.Response(429, headers={"retry-after": "120"}))
    with pytest.raises(LLMError, match=r"attempt 1 of 3\); try again in 120s"):
        await poster(handler, sleeps=sleeps).post("/", {})
    assert sleeps.calls == []


async def test_a_client_error_is_not_retried_and_its_detail_is_redacted() -> None:
    # Assembled at runtime so the secret scanner does not flag a fake key.
    fake_key = "sk-" + "live-123456"
    body = {"error": {"message": f"bad request: api_key={fake_key} rejected"}}
    handler = answers(httpx.Response(400, json=body))
    with pytest.raises(LLMError) as raised:
        await poster(handler).post("/", {})
    assert fake_key not in str(raised.value)
    assert str(raised.value).startswith("Test answered HTTP 400: bad request: api_key=[REDACTED]")


async def test_an_answer_that_is_not_json_is_an_error() -> None:
    handler = answers(httpx.Response(200, text="<html>"))
    with pytest.raises(LLMError, match="not JSON"):
        await poster(handler).post("/", {})


@pytest.mark.parametrize(
    ("response", "detail"),
    [
        (httpx.Response(404, text="no such model"), "no such model"),
        (httpx.Response(404, json={"error": "model not found"}), "model not found"),
        (httpx.Response(404, json=["odd"]), "['odd']"),
    ],
)
async def test_error_detail_comes_from_whatever_the_body_holds(
    response: httpx.Response, detail: str
) -> None:
    with pytest.raises(LLMError, match=re.escape(f"HTTP 404: {detail}")):
        await poster(answers(response)).post("/", {})


def google_429(delay: Any) -> httpx.Response:
    return httpx.Response(
        429,
        json={
            "error": {
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}
                ]
            }
        },
    )


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(429, headers={"retry-after": "3.5"}), 3.5),
        (httpx.Response(429, headers={"retry-after": "-1"}), 0.0),
        (google_429("17s"), 17.0),
        (google_429("0.5s"), 0.5),
        (google_429("soon"), None),
        (httpx.Response(429, json={"error": {"details": "none"}}), None),
        (httpx.Response(429, json={"error": {"details": ["text"]}}), None),
        (httpx.Response(429, text="slow down"), None),
        (httpx.Response(429, headers={"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}), None),
    ],
)
def test_retry_delay(response: httpx.Response, expected: float | None) -> None:
    assert retry_delay(response) == expected


async def test_rate_limiter_spaces_requests() -> None:
    now = [100.0]
    sleeps = Sleeps()

    async def sleep(seconds: float) -> None:
        await sleeps(seconds)
        now[0] += seconds

    limiter = RateLimiter(30, clock=lambda: now[0], sleep=sleep)
    await limiter.wait()
    await limiter.wait()
    now[0] += 5
    await limiter.wait()
    # The second request waited 2 s; after 5 s idle, the third didn't wait at all.
    assert sleeps.calls == [2.0]


def test_inline_refs_replaces_references_with_their_definitions() -> None:
    schema = {
        "type": "object",
        "$defs": {"Service": {"type": "string", "enum": ["a", "b"], "title": "Service"}},
        "properties": {
            "service": {"$ref": "#/$defs/Service", "description": "which one"},
            "many": {"type": "array", "items": {"$ref": "#/$defs/Service"}},
            "either": {"anyOf": [{"$ref": "#/$defs/Service"}, {"type": "null"}]},
        },
    }
    assert inline_refs(schema) == {
        "type": "object",
        "properties": {
            "service": {
                "type": "string",
                "enum": ["a", "b"],
                "title": "Service",
                "description": "which one",
            },
            "many": {
                "type": "array",
                "items": {"type": "string", "enum": ["a", "b"], "title": "Service"},
            },
            "either": {
                "anyOf": [
                    {"type": "string", "enum": ["a", "b"], "title": "Service"},
                    {"type": "null"},
                ]
            },
        },
    }
    assert "$defs" in schema  # the input is left alone


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ({"properties": {"x": {"$ref": "https://example.com/s"}}}, "unsupported"),
        ({"properties": {"x": {"$ref": "#/$defs/Missing"}}}, "unsupported"),
        (
            {"$defs": {"A": {"items": {"$ref": "#/$defs/A"}}}, "items": {"$ref": "#/$defs/A"}},
            "recursive",
        ),
    ],
)
def test_inline_refs_rejects_what_it_cannot_inline(schema: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        inline_refs(schema)


def test_redaction_is_the_same_as_the_tool_servers() -> None:
    """Both redact with the same rules: the server before results leave it, the agent
    before anything reaches a model. Two copies, kept identical by this test."""
    server = AGENT.parent / "mcp-observability/src/mcp_observability/redaction.py"
    agent = AGENT / "src/incident_agent/redaction.py"
    assert agent.read_text() == server.read_text()
