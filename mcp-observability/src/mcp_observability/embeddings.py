"""Text to vectors for runbook search: Gemini's embedding model, or a local hashing fallback.

Vectors from different models live in different spaces and can't be compared, so
every stored vector is tagged with `Embedder.model` and a search only compares
vectors made by the model it embedded the query with.
"""

import asyncio
import hashlib
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol

import httpx

from mcp_observability.errors import ToolCallError
from mcp_observability.redaction import redact_text
from mcp_observability.runbooks import Chunk

# Both embedders produce this many dimensions, so one vector(768) column holds either.
# 768 is one of the sizes Gemini recommends, and a quarter of its default 3072.
DIMENSIONS = 768

Sleep = Callable[[float], Awaitable[None]]


class Embedder(Protocol):
    @property
    def model(self) -> str:
        """Stored with every vector; a different value means an incompatible space."""
        ...

    async def embed_documents(self, chunks: Sequence[Chunk]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


# --- Hashing: deterministic, local, no key ---------------------------------------------

# Words too common to say anything about a failure.
# One string, split: a list literal would put each word on its own line.
_STOP_WORDS = frozenset(
    "a an and are as at be by for from has in is it its of on or that the this to was "  # noqa: SIM905
    "what when which with".split()
)
_WORD = re.compile(r"[a-z0-9]+")


def _features(text: str) -> list[str]:
    words = [w for w in _WORD.findall(text.lower()) if w not in _STOP_WORDS]
    # Word pairs keep a little word order: "pool exhausted" is not "exhausted pool".
    return words + [f"{a} {b}" for a, b in zip(words, words[1:], strict=False)]


class HashingEmbedder:
    """The hashing trick: each word and word pair adds +1 or -1 to one of DIMENSIONS
    buckets chosen by its hash. Texts that share words point the same way, so this
    is keyword search in vector form; it knows nothing about meaning (it won't match
    "slow" with "latency"). Used when there is no API key: CI and unit tests."""

    model = f"hashing-v1/{DIMENSIONS}"

    async def embed_documents(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        return [self.vector(chunk.text) for chunk in chunks]

    async def embed_query(self, text: str) -> list[float]:
        vector = self.vector(text)
        if not any(vector):
            # A zero vector has no direction; cosine similarity with it is undefined.
            raise ToolCallError("the query has no searchable words")
        return vector

    @staticmethod
    def vector(text: str) -> list[float]:
        vector = [0.0] * DIMENSIONS
        for feature in _features(text):
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            bucket = int.from_bytes(digest, "big")
            # The sign comes from a different bit than the bucket; random signs make
            # two features sharing a bucket cancel out on average instead of adding up.
            vector[bucket % DIMENSIONS] += 1.0 if bucket >> 63 else -1.0
        return vector


# --- Gemini --------------------------------------------------------------------------


class RateLimiter:
    """Spaces requests at least 60/per_minute seconds apart. Client-side, so a burst
    never reaches the free tier's per-minute limit in the first place."""

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._interval = 60.0 / per_minute
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self._clock()
            start = max(now, self._next)
            if start > now:
                await self._sleep(start - now)
            self._next = start + self._interval


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
# Not configurable: the text prefixes below are this model's format, and its vectors
# can't be compared with another model's. Changing it is a code change and a re-index.
GEMINI_MODEL = "gemini-embedding-2"
# Texts per batchEmbedContents request.
BATCH_SIZE = 100
_RETRYABLE = {429, 500, 502, 503, 504}


class GeminiEmbedder:
    """Gemini's embedding API over plain HTTP. gemini-embedding-2 takes no task type;
    the docs ask for a prefix instead, a different one for documents and queries, so
    a short question and a long section can still land close together."""

    model = f"{GEMINI_MODEL}/{DIMENSIONS}"

    def __init__(
        self,
        api_key: str,
        *,
        requests_per_minute: int,
        timeout_s: float,
        max_attempts: int,
        max_wait_s: float,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._max_attempts = max_attempts
        self._max_wait_s = max_wait_s
        self._transport = transport
        self._sleep = sleep
        self._limiter = limiter or RateLimiter(requests_per_minute, sleep=sleep)

    async def embed_documents(self, chunks: Sequence[Chunk]) -> list[list[float]]:
        texts = [f"title: {c.title} | text: {c.section}\n\n{c.body}" for c in chunks]
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            vectors += await self._embed(texts[start : start + BATCH_SIZE])
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        return (await self._embed([f"task: search result | query: {text}"]))[0]

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        if not self._api_key:
            raise ToolCallError("Gemini embeddings are not configured (GEMINI_API_KEY is empty)")
        body = {
            "requests": [
                {
                    "model": f"models/{GEMINI_MODEL}",
                    "content": {"parts": [{"text": text}]},
                    "outputDimensionality": DIMENSIONS,
                }
                for text in texts
            ]
        }
        answer = await self._post(f"/models/{GEMINI_MODEL}:batchEmbedContents", body)
        try:
            vectors = [[float(x) for x in e["values"]] for e in answer["embeddings"]]
        except (KeyError, TypeError, ValueError):
            raise ToolCallError("Gemini answered without embeddings") from None
        if len(vectors) != len(texts):
            raise ToolCallError(f"Gemini returned {len(vectors)} embeddings for {len(texts)} texts")
        if any(len(v) != DIMENSIONS for v in vectors):
            raise ToolCallError(f"Gemini returned embeddings that are not {DIMENSIONS}-dimensional")
        return vectors

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        waited = 0.0
        for attempt in range(1, self._max_attempts + 1):
            await self._limiter.wait()
            try:
                return await self._attempt(path, body, attempt)
            except _RetryableError as exc:
                if attempt == self._max_attempts or waited + exc.delay > self._max_wait_s:
                    raise ToolCallError(
                        f"{exc} (attempt {attempt} of {self._max_attempts}); "
                        f"try again in {exc.delay:.0f}s"
                    ) from None
                await self._sleep(exc.delay)
                waited += exc.delay
        raise AssertionError("unreachable")  # pragma: no cover

    async def _attempt(self, path: str, body: dict[str, Any], attempt: int) -> Any:
        """The parsed answer. Raises _RetryableError for a failure worth another try, and
        ToolCallError for one a retry can't fix."""
        backoff = float(2 ** (attempt - 1))  # 1, 2, 4, ... seconds
        try:
            async with httpx.AsyncClient(
                base_url=GEMINI_URL, timeout=self._timeout_s, transport=self._transport
            ) as client:
                # The key goes in a header, never the URL, so it can't end up in a
                # logged URL or an error message that quotes one.
                response = await client.post(
                    path, json=body, headers={"x-goog-api-key": self._api_key}
                )
        except httpx.TimeoutException:
            raise _RetryableError(
                f"Gemini did not answer within {self._timeout_s:g}s", backoff
            ) from None
        except httpx.HTTPError as exc:
            raise _RetryableError(
                f"Gemini is unreachable ({type(exc).__name__})", backoff
            ) from None
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise ToolCallError("Gemini answered with something that is not JSON") from None
        message = _error_message(response)
        if response.status_code in _RETRYABLE:
            raise _RetryableError(message, _retry_delay(response) or backoff)
        raise ToolCallError(message)


class _RetryableError(Exception):
    def __init__(self, message: str, delay: float) -> None:
        super().__init__(message)
        self.delay = delay


def _error_message(response: httpx.Response) -> str:
    try:
        detail = str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        detail = response.text
    # Error text is shown to the model and logged; never let it carry the key.
    return f"Gemini rejected the request (HTTP {response.status_code}): {redact_text(detail[:200])}"


def _retry_delay(response: httpx.Response) -> float | None:
    """How long the server asked us to wait: a Retry-After header, or Google's RetryInfo
    detail in the error body ({"retryDelay": "37s"})."""
    header = response.headers.get("retry-after")
    if header:
        try:
            return max(0.0, float(header))
        except ValueError:
            pass  # an HTTP date; fall back to the body or our own backoff
    try:
        details = response.json()["error"]["details"]
        for detail in details:
            if str(detail.get("@type", "")).endswith("RetryInfo"):
                return max(0.0, float(str(detail["retryDelay"]).removesuffix("s")))
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


Provider = Literal["gemini", "hashing"]


def make_embedder(
    provider: Provider,
    api_key: str,
    *,
    requests_per_minute: int,
    timeout_s: float,
    max_attempts: int,
    max_wait_s: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Embedder:
    if provider == "hashing":
        return HashingEmbedder()
    return GeminiEmbedder(
        api_key,
        requests_per_minute=requests_per_minute,
        timeout_s=timeout_s,
        max_attempts=max_attempts,
        max_wait_s=max_wait_s,
        transport=transport,
    )
