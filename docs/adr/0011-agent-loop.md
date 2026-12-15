# 0011. Incident agent: a plain-Python loop with native tool calling, one investigation per incident

- Status: Accepted
- Date: 2026-12-15

## Context

The agent receives Alertmanager's webhook, decides which alerts belong to one
incident, and investigates each incident with an LLM that calls the read-only
MCP tools (ADR 0009). The spec asks for a loop written in plain Python, "no
heavy framework", with step, token and wall-clock budgets, untrusted tool
output, redaction, Pydantic-validated output with one repair retry, and a safe
failure. The model runs on Gemini's free tier, whose rate limits are low and
unpublished per model. Everything has to fit the laptop's memory budget.

## Decision

- **One loop in `loop.py`, one provider call per step.** The model sees the
  eight MCP tools plus `submit_diagnosis`, a tool whose JSON Schema is the
  Pydantic `Diagnosis` model with the topology's nodes as an enum. Answering
  through a tool lets every provider's native tool calling deliver the answer
  as structured arguments, and the schema the model sees is the one that is
  validated.
- **Guardrails, each a few lines of the loop:**
  - at most 4 tool calls run per turn, one after another;
  - a call identical to an earlier one is not run again;
  - each result is redacted again, cut to 16,000 characters, and fenced
    between `<untrusted-data>` tags with its `tool_call_id`;
  - text that looks like an injection attempt is logged and flagged on the
    stored call, never removed;
  - when steps (10), tokens (150,000) or wall-clock time (240 s) run out, one
    final turn offers only `submit_diagnosis`;
  - an invalid submission, or a turn with no tool call, gets one repair
    request; a second failure ends the investigation as failed, for a human;
  - a hard timeout of 240 s + 60 s bounds the whole investigation.
- **Grouping before investigating** (`grouping.py`). The same Alertmanager
  fingerprint in an open incident is a repeat. Otherwise an alert joins the
  open incident that last took an alert within 15 minutes, if that incident
  has a service equal or adjacent to the alert's in the topology (a dependency
  edge or a shared Kafka topic). Otherwise it opens a new incident. One
  Postgres advisory lock serializes placement. An incident resolves when all
  its alerts have.
- **One investigation per incident, after a 30 s settle delay, one at a time.**
  A single worker task takes incidents from a queue. That keeps the agent
  within the free tier's rate limit and the tool server's three-call cap, and
  it needs no extra memory.
- **Everything is stored.** The agent's own database stores incidents, alerts,
  investigations, every step and tool call, and the diagnosis with each
  evidence item's check. All of it is readable at `GET /incidents/{id}`.

## Consequences

- Every guardrail can be read and tested in one file. The loop tests drive it
  with a scripted provider: budgets, repair, failure, injection, redaction.
- Sequential tool calls are slower than parallel ones, but stay under the
  tool server's cap without coordination.
- The rule against repeated calls came from a live run: given a sparse,
  canned topology result, `gemini-3.5-flash-lite` called
  `get_service_topology` eight times in a row until the step budget ran out.
  The cost of the rule is that a query cannot be re-run to see newer data
  within one investigation.
- Alerts that join an incident after its investigation started are recorded
  but not investigated again.
- An investigation cut off by a restart is marked failed rather than re-run.
  Whatever stopped it could happen again, and a human should look either way.

## Alternatives considered

- **An agent framework (LangGraph, the provider SDKs' agent runners).** These
  would provide the loop for less code. But the spec asks for plain Python,
  and every guardrail above would then live in framework configuration and
  callbacks, which are harder to read, test and explain.
- **JSON in the reply text, parsed afterwards.** This works with any model.
  But it needs prompt-level format instructions and a parser that tolerates
  near-JSON, where native tool calling returns parsed arguments.
- **Parallel investigations.** They would finish incidents faster when several
  open at once, but they would multiply the request rate on a free tier with
  unknown limits.
