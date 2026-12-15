# 0012. LLM providers: one interface over the providers' REST APIs, Gemini by default

- Status: Accepted
- Date: 2026-12-15

## Context

The spec asks for one interface with three implementations, chosen by an
environment variable: `gemini` (default, free tier), `anthropic` and `ollama`,
plus a `fake` with scripted responses for tests and CI. No provider SDK may be
called outside the provider module. The free tier needs a client-side rate
limiter and retry with backoff on 429. Every dependency has to be approved
and justified.

## Decision

- **`LLMProvider.complete(system, messages, tools) -> ModelTurn`.** Messages
  are `UserText`, `ModelTurn` (text, tool calls, usage, stop reason) and
  `ToolResults` (optionally followed by text in the same user turn). Each
  provider maps them to its own wire format and back. A stop reason is one of
  `tool_calls`, `end`, `max_tokens`, `refused` or `other`.
- **REST with httpx, not the provider SDKs.** httpx was already approved, and
  three request shapes are small. One `JsonPoster` serves all three providers:
  - a client-side rate limiter;
  - retries on 408, 429, 500, 502, 503, 504 and 529, after `Retry-After`,
    Google's `RetryInfo`, or a 1, 2, 4 s backoff;
  - a cap on the total wait;
  - error bodies redacted and shortened before they reach a message.
- **A model turn keeps the provider's raw turn and is sent back unchanged.**
  Gemini rejects a function call returned without its thought signature
  (verified live: HTTP 400). Anthropic requires thinking blocks to be passed
  back as they were.
- **Gemini by default, `gemini-3.5-flash-lite`, at 10 requests a minute.**
  Model and limit are settings. Google does not publish the free tier's
  per-model limits, so 10 per minute is a cautious guess, not a measured
  limit.
- **The fake provider plays a list of turns.** A turn can be a function of the
  conversation, so a scripted answer can cite a `tool_call_id` that exists
  only at run time. Tests use it, and so does CI's smoke test
  (`LLM_PROVIDER=fake`, `smoke.py`), with no key.

## Consequences

- No new dependency. The agent's runtime dependencies are FastAPI, uvicorn,
  httpx, mcp, psycopg (with its pool), pydantic and PyYAML.
- The wire formats are ours to keep up to date. Tests pin each request body
  and response parser, and Gemini was checked live (`docs/learning/phase-5.md`
  lists what). Anthropic and Ollama are implemented from their documentation
  and tested against recorded shapes, but not called live: there is no
  Anthropic key, and the laptop must not run Ollama.
- Tool schemas are sent with `$ref`s inlined (`schema.py`), because it was not
  verified that every provider resolves `$defs`.

## Alternatives considered

- **The official SDKs (google-genai, anthropic, ollama).** They give typed
  requests and built-in retries, but add three dependencies to the image and
  would need adapters around three different retry and error models anyway.
- **An OpenAI-compatible layer for all three.** That is one format, but
  Gemini's thought signatures and Anthropic's thinking blocks don't survive
  it, and it adds a dependency.
