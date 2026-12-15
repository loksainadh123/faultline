# 0009. MCP tool server: read-only named tools over HTTP, in their own container

- Status: Accepted
- Date: 2026-12-14

## Context

The incident agent (Phase 5) diagnoses a fault from evidence: metrics, logs,
traces, the deploy log, the service topology and runbooks. It gets that
evidence through tools, and an LLM chooses the tool calls and their arguments.
So the tools must be safe whatever the model asks for. They must not write
anything, must not run expensive or unbounded queries, and must not return
secrets or personal data, because tool output goes into a prompt and to a
provider. Every result must also be citable, so a diagnosis can point at the
exact call its evidence came from. The spec requires the tools to be served
over MCP, and everything has to fit the laptop budget.

## Decision

- **Its own container, MCP over stateless streamable HTTP.**
  `mcp-observability` runs in the `agent` profile on port 8087, bound to
  127.0.0.1. Each request gets one JSON response, and the server keeps no
  session, so a restart never breaks the agent. Requests whose Host header is
  not on an allowlist get 421 (DNS rebinding protection).
- **Eight tools, each a named question rather than a query language:**
  `get_service_topology`, `query_metrics`, `get_kafka_lag`, `search_logs`,
  `get_trace`, `find_slow_spans`, `get_recent_deploys` and `search_runbooks`.
  `query_metrics` takes one of 15 templates (such as `http_error_ratio` or
  `db_pool_pending`), a service and a window of up to 60 minutes; the server
  writes the PromQL. `search_logs` takes a container from a fixed list, a
  level and a literal text filter; the server writes the LogQL. Every argument
  is an enum or a bounded string or number, and the JSON Schema the model sees
  says so.
- **Two layers that every call goes through** (`toolkit.py`).
  - A middleware runs before the SDK validates the arguments. It assigns the
    `tool_call_id`, rejects arguments the tool doesn't declare (the SDK would
    drop them silently), and writes one log line per call. It also puts the id
    into every error message.
  - A wrapper around each tool runs inside the call. It enforces a 10 s
    timeout and redacts secrets, card numbers and email addresses. It stamps
    the id and cuts the result to 16 KiB, dropping list items from the end and
    setting `truncated`.
- **Database access through a role that can only read.** `mcp_reader` can
  SELECT the deploy log and the runbook index, and nothing else. Its
  transactions are read-only by default, and its statement timeout is 5 s.
  The server opens one connection per call rather than keeping a pool: calls
  are rare, and Postgres allows only 60 connections for the whole stack.
- **Some data is left out on purpose.** `search_logs` can't read Toxiproxy's
  logs, because they name the injected fault, the answer an eval checks. It
  can't read the server's own logs either, which record the agent's tool calls.
- **At most three calls at once.** With `--limit-concurrency 4`, uvicorn
  answers 503 when a request arrives and 4 connections are open, counting
  that request's own connection and any idle keep-alive ones. A fourth
  concurrent call gets the 503 at once instead of queueing. Eight concurrent
  large calls had taken the container to its 96 MiB limit.

## Consequences

- The tools can't be turned into a write path or a resource hog, whatever the
  model sends. The read-only guarantee is enforced by the role, the template
  list and the absence of write code, not by the prompt.
- The agent can only ask what the templates and filters allow. A fault whose
  signal no template covers is invisible to it. Adding a template is a code
  change with a test, which is the intended cost.
- Every result carries a `tool_call_id`, which also appears in the server's
  log line for that call. Phase 5 checks that each piece of evidence in a
  diagnosis cites one.
- The agent's MCP client must retry on 503 (Phase 5).
- Tool output is still untrusted. Redaction removes secrets, not instructions:
  a log line can say anything, and the server's instructions tell the model
  so. Phase 5 handles that on the agent's side.

## Alternatives considered

- **stdio, with the server as a subprocess of the agent.** That is simpler to
  start, but the two would share a container and a memory limit, and the
  server couldn't be called on its own with `curl` in the smoke tests.
- **Raw PromQL and LogQL tools.** They are more flexible, but the model could
  write an expensive or wrong query, and validating free-form query text is
  much harder than validating an enum.
- **Tools as plain functions inside the agent.** No protocol boundary and no
  separate process; the spec asks for MCP, and the boundary is where the
  limits and the audit log live.
- **A connection pool for Postgres.** It would hold idle connections against
  the stack's limit of 60, for a tool called a few times per incident.
