"""One way to POST to an LLM API: rate-limited, retried, and with errors that are safe
to show.

Free tiers limit requests per minute, so a client-side limiter spaces requests out
before they are sent, and a 429 that still happens is retried after the delay the
provider asks for. Server errors and timeouts are retried with exponential backoff.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from incident_agent.llm.base import LLMError
from incident_agent.redaction import redact_text

Sleep = Callable[[float], Awaitable[None]]

# 529 is Anthropic's "overloaded".
RETRYABLE = frozenset({408, 429, 500, 502, 503, 504, 529})


class RateLimiter:
    """Spaces requests at least 60/per_minute seconds apart."""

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


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    # Never wait longer than this in total across retries; a longer wait is reported.
    max_wait_s: float = 90.0


DEFAULT_POLICY = RetryPolicy()


class JsonPoster:
    def __init__(
        self,
        provider: str,
        base_url: str,
        headers: Mapping[str, str],
        *,
        timeout_s: float,
        limiter: RateLimiter,
        policy: RetryPolicy,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._provider = provider
        self._base_url = base_url
        self._headers = dict(headers)
        self._timeout_s = timeout_s
        self._limiter = limiter
        self._policy = policy
        self._transport = transport
        self._sleep = sleep

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        waited = 0.0
        attempts = self._policy.max_attempts
        for attempt in range(1, attempts + 1):
            await self._limiter.wait()
            try:
                return await self._attempt(path, body, attempt)
            except _RetryableError as exc:
                if attempt == attempts or waited + exc.delay > self._policy.max_wait_s:
                    raise LLMError(
                        f"{exc} (attempt {attempt} of {attempts}); try again in {exc.delay:.0f}s"
                    ) from None
                await self._sleep(exc.delay)
                waited += exc.delay
        raise AssertionError("unreachable")  # pragma: no cover

    async def _attempt(self, path: str, body: dict[str, Any], attempt: int) -> Any:
        backoff = float(2 ** (attempt - 1))  # 1, 2, 4, ... seconds
        name = self._provider
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=self._timeout_s, transport=self._transport
            ) as client:
                # Keys travel in headers, never in the URL, so they can't end up in a
                # logged URL or in an error message that quotes one.
                response = await client.post(path, json=body, headers=self._headers)
        except httpx.TimeoutException:
            raise _RetryableError(
                f"{name} did not answer within {self._timeout_s:g}s", backoff
            ) from None
        except httpx.HTTPError as exc:
            raise _RetryableError(
                f"{name} is unreachable ({type(exc).__name__})", backoff
            ) from None
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError:
                raise LLMError(f"{name} answered with something that is not JSON") from None
        message = f"{name} answered HTTP {response.status_code}: {_error_detail(response)}"
        if response.status_code in RETRYABLE:
            raise _RetryableError(message, retry_delay(response) or backoff)
        raise LLMError(message)


class _RetryableError(Exception):
    def __init__(self, message: str, delay: float) -> None:
        super().__init__(message)
        self.delay = delay


def _error_detail(response: httpx.Response) -> str:
    """The provider's own message (Gemini, Anthropic and Ollama all put one in the body),
    cut short and redacted: an error can echo the request, which may hold anything."""
    try:
        data = response.json()
        error = data.get("error") if isinstance(data, dict) else None
        detail = str(error.get("message", error) if isinstance(error, dict) else error or data)
    except ValueError:
        detail = response.text or response.reason_phrase
    return redact_text(detail)[:300]


_SECONDS = re.compile(r"^(\d+(?:\.\d+)?)s$")


def retry_delay(response: httpx.Response) -> float | None:
    """Seconds the provider asked us to wait: the Retry-After header (Anthropic, and
    any HTTP server), or Google's RetryInfo detail in the body ("retryDelay": "17s")."""
    header = response.headers.get("retry-after", "")
    try:
        return max(float(header), 0.0)
    except ValueError:
        pass
    try:
        details = response.json()["error"]["details"]
    except (ValueError, KeyError, TypeError):
        return None
    for detail in details if isinstance(details, list) else []:
        match = (
            _SECONDS.match(str(detail.get("retryDelay", ""))) if isinstance(detail, dict) else None
        )
        if match:
            return float(match.group(1))
    return None
