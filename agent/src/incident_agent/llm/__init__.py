"""LLM providers behind one interface. Provider APIs are called only in this package."""

from typing import Literal

import httpx

from incident_agent.llm import anthropic, gemini, ollama
from incident_agent.llm.base import LLMError, LLMProvider
from incident_agent.llm.http import RateLimiter

ProviderName = Literal["gemini", "anthropic", "ollama", "fake"]

DEFAULT_MODELS: dict[str, str] = {
    "gemini": gemini.DEFAULT_MODEL,
    "anthropic": anthropic.DEFAULT_MODEL,
    "ollama": ollama.DEFAULT_MODEL,
}


def make_provider(
    name: ProviderName,
    *,
    model: str,
    gemini_api_key: str,
    anthropic_api_key: str,
    ollama_url: str,
    requests_per_minute: int,
    timeout_s: float,
    max_output_tokens: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LLMProvider:
    """The provider named by LLM_PROVIDER. `fake` is built by its caller with a script."""
    limiter = RateLimiter(requests_per_minute)
    model = model or DEFAULT_MODELS.get(name, "")
    if name == "gemini":
        return gemini.GeminiProvider(
            gemini_api_key,
            model,
            limiter=limiter,
            timeout_s=timeout_s,
            max_output_tokens=max_output_tokens,
            transport=transport,
        )
    if name == "anthropic":
        return anthropic.AnthropicProvider(
            anthropic_api_key,
            model,
            limiter=limiter,
            timeout_s=timeout_s,
            max_output_tokens=max_output_tokens,
            transport=transport,
        )
    if name == "ollama":
        return ollama.OllamaProvider(
            ollama_url,
            model,
            limiter=limiter,
            timeout_s=timeout_s,
            max_output_tokens=max_output_tokens,
            transport=transport,
        )
    raise LLMError(f"no provider called {name!r} can be built from settings")


__all__ = ["DEFAULT_MODELS", "LLMError", "LLMProvider", "ProviderName", "make_provider"]
