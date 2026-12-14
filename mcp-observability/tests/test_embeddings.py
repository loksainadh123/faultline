import json
import math
from typing import Any

import httpx
import pytest

from mcp_observability.embeddings import (
    BATCH_SIZE,
    DIMENSIONS,
    GeminiEmbedder,
    HashingEmbedder,
    RateLimiter,
    make_embedder,
)
from mcp_observability.errors import ToolCallError
from mcp_observability.runbooks import Chunk

# Built at runtime: a literal shaped like a Google key would trip the secret scan.
FAKE_KEY = "AIza" + "Sy" + "A" * 33
CHUNK = Chunk("dependency_down", "Dependency down", "Symptoms", "Connections are refused.")


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


# --- Hashing --------------------------------------------------------------------------


async def test_hashing_is_deterministic_and_has_the_shared_size() -> None:
    embedder = HashingEmbedder()
    first = await embedder.embed_query("redis connection refused")
    assert first == await embedder.embed_query("redis connection refused")
    assert len(first) == DIMENSIONS
    assert embedder.model == "hashing-v1/768"


async def test_hashing_puts_texts_with_shared_words_closer() -> None:
    embedder = HashingEmbedder()
    query = await embedder.embed_query("connection pool exhausted, requests waiting")
    close = HashingEmbedder.vector("the connection pool is exhausted and requests are waiting")
    far = HashingEmbedder.vector("kafka consumer lag keeps growing")
    assert cosine(query, close) > 0.5
    assert cosine(query, close) > cosine(query, far)


async def test_hashing_ignores_case_punctuation_and_stop_words() -> None:
    assert HashingEmbedder.vector("Redis is DOWN!") == HashingEmbedder.vector("redis down")


async def test_hashing_refuses_a_query_without_words() -> None:
    with pytest.raises(ToolCallError, match="no searchable words"):
        await HashingEmbedder().embed_query("the ... is ???")


async def test_hashing_embeds_chunks_by_their_text() -> None:
    [vector] = await HashingEmbedder().embed_documents([CHUNK])
    assert vector == HashingEmbedder.vector(CHUNK.text)


# --- Gemini ---------------------------------------------------------------------------


class FakeGemini:
    """Answers batchEmbedContents with one vector per text, or a queued failure first."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.failures: list[httpx.Response | Exception] = []
        self.dimensions = DIMENSIONS

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if self.failures:
                failure = self.failures.pop(0)
                if isinstance(failure, Exception):
                    raise failure
                return failure
            texts = json.loads(request.content)["requests"]
            vectors = [{"values": [0.5] * self.dimensions} for _ in texts]
            return httpx.Response(200, json={"embeddings": vectors})

        return httpx.MockTransport(handle)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def gemini(
    fake: FakeGemini,
    sleeps: Sleeps,
    *,
    api_key: str = FAKE_KEY,
    max_attempts: int = 4,
    max_wait_s: float = 60,
) -> GeminiEmbedder:
    return GeminiEmbedder(
        api_key,
        requests_per_minute=6000,
        timeout_s=5,
        max_attempts=max_attempts,
        max_wait_s=max_wait_s,
        transport=fake.transport(),
        sleep=sleeps,
        # Its own recorder: only the retry waits are checked here.
        limiter=RateLimiter(6000, clock=lambda: 0.0, sleep=Sleeps()),
    )


def rate_limited(**headers: str) -> httpx.Response:
    return httpx.Response(
        429,
        headers=headers,
        json={
            "error": {
                "code": 429,
                "message": "Resource has been exhausted (e.g. check quota).",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}
                ],
            }
        },
    )


async def test_gemini_request_shape() -> None:
    fake = FakeGemini()
    embedder = gemini(fake, Sleeps())
    assert len(await embedder.embed_documents([CHUNK])) == 1
    assert len(await embedder.embed_query("why are payments failing")) == DIMENSIONS
    document, query = fake.requests
    assert str(document.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-embedding-2:batchEmbedContents"
    )
    # The key travels in a header only.
    assert document.headers["x-goog-api-key"] == FAKE_KEY
    assert FAKE_KEY not in str(document.url)
    [doc_request] = json.loads(document.content)["requests"]
    assert doc_request == {
        "model": "models/gemini-embedding-2",
        "content": {
            "parts": [
                {"text": "title: Dependency down | text: Symptoms\n\nConnections are refused."}
            ]
        },
        "outputDimensionality": 768,
    }
    [query_request] = json.loads(query.content)["requests"]
    assert query_request["content"]["parts"][0]["text"] == (
        "task: search result | query: why are payments failing"
    )
    assert embedder.model == "gemini-embedding-2/768"


async def test_gemini_sends_documents_in_batches() -> None:
    fake = FakeGemini()
    chunks = [CHUNK] * (BATCH_SIZE + 1)
    assert len(await gemini(fake, Sleeps()).embed_documents(chunks)) == BATCH_SIZE + 1
    assert [len(body["requests"]) for body in fake.bodies()] == [BATCH_SIZE, 1]


async def test_gemini_waits_as_long_as_a_rate_limit_answer_asks() -> None:
    fake = FakeGemini()
    fake.failures = [rate_limited(), rate_limited(**{"Retry-After": "3"})]
    sleeps = Sleeps()
    await gemini(fake, sleeps).embed_query("q")
    # RetryInfo in the body first, then the Retry-After header.
    assert sleeps.calls == [7.0, 3.0]
    assert len(fake.requests) == 3


async def test_gemini_backs_off_exponentially_without_a_hint() -> None:
    fake = FakeGemini()
    fake.failures = [
        httpx.Response(503, json={"error": {"message": "overloaded"}}),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.Response(500, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
    ]
    sleeps = Sleeps()
    await gemini(fake, sleeps, max_attempts=5).embed_query("q")
    assert sleeps.calls == [1.0, 2.0, 4.0, 8.0]


async def test_gemini_ignores_error_details_that_are_not_retry_info() -> None:
    fake = FakeGemini()
    fake.failures = [
        httpx.Response(
            429,
            json={
                "error": {
                    "message": "quota",
                    "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo"}],
                }
            },
        )
    ]
    sleeps = Sleeps()
    await gemini(fake, sleeps).embed_query("q")
    assert sleeps.calls == [1.0]


async def test_gemini_gives_up_when_the_wait_would_exceed_its_budget() -> None:
    fake = FakeGemini()
    fake.failures = [rate_limited()]
    sleeps = Sleeps()
    with pytest.raises(ToolCallError) as error:
        await gemini(fake, sleeps, max_wait_s=5).embed_query("q")
    assert str(error.value) == (
        "Gemini rejected the request (HTTP 429): Resource has been exhausted (e.g. check quota). "
        "(attempt 1 of 4); try again in 7s"
    )
    assert sleeps.calls == []


async def test_gemini_gives_up_after_its_attempts() -> None:
    fake = FakeGemini()
    fake.failures = [httpx.ReadTimeout("slow")] * 2
    with pytest.raises(ToolCallError, match=r"did not answer within 5s \(attempt 2 of 2\)"):
        await gemini(fake, Sleeps(), max_attempts=2).embed_query("q")


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (
            httpx.Response(400, json={"error": {"message": "API key not valid."}}),
            "Gemini rejected the request (HTTP 400): API key not valid.",
        ),
        (httpx.Response(403, text="forbidden"), "(HTTP 403): forbidden"),
        (httpx.Response(200, text="<html>"), "not JSON"),
        (httpx.Response(200, json={"oops": []}), "without embeddings"),
        (httpx.Response(200, json={"embeddings": []}), "returned 0 embeddings for 1 texts"),
    ],
)
async def test_gemini_errors_a_retry_cannot_fix(response: httpx.Response, message: str) -> None:
    fake = FakeGemini()
    fake.failures = [response]
    with pytest.raises(ToolCallError, match=message.replace("(", r"\(").replace(")", r"\)")):
        await gemini(fake, Sleeps()).embed_query("q")
    assert len(fake.requests) == 1


async def test_gemini_rejects_vectors_of_the_wrong_size() -> None:
    fake = FakeGemini()
    fake.dimensions = 3072
    with pytest.raises(ToolCallError, match="not 768-dimensional"):
        await gemini(fake, Sleeps()).embed_query("q")


async def test_gemini_error_text_never_carries_the_key() -> None:
    fake = FakeGemini()
    fake.failures = [httpx.Response(400, json={"error": {"message": f"bad key {FAKE_KEY}"}})]
    with pytest.raises(ToolCallError) as error:
        await gemini(fake, Sleeps()).embed_query("q")
    assert FAKE_KEY not in str(error.value)


async def test_gemini_without_a_key_says_so_and_sends_nothing() -> None:
    fake = FakeGemini()
    with pytest.raises(ToolCallError, match="GEMINI_API_KEY is empty"):
        await gemini(fake, Sleeps(), api_key="").embed_query("q")
    assert fake.requests == []


async def test_rate_limiter_spaces_requests() -> None:
    now = [100.0]
    sleeps = Sleeps()

    async def sleep(seconds: float) -> None:
        await sleeps(seconds)
        now[0] += seconds

    limiter = RateLimiter(30, clock=lambda: now[0], sleep=sleep)
    await limiter.wait()
    await limiter.wait()
    now[0] += 0.5
    await limiter.wait()
    now[0] += 10
    await limiter.wait()
    # 30 per minute: one every 2 s. The first and the one after a long pause don't wait.
    assert sleeps.calls == [2.0, 1.5]


def test_make_embedder_picks_the_provider() -> None:
    options: dict[str, Any] = {
        "requests_per_minute": 30,
        "timeout_s": 5,
        "max_attempts": 2,
        "max_wait_s": 5,
    }
    assert isinstance(make_embedder("hashing", "", **options), HashingEmbedder)
    assert isinstance(make_embedder("gemini", FAKE_KEY, **options), GeminiEmbedder)
