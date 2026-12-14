# Faultline — working agreement for Claude Code

Faultline is an AI on-call copilot for microservices: a small demo shop, full
observability + fault injection with ground truth, an incident agent that uses
read-only MCP tools, and an evaluation harness that scores the agent.

The owner must be able to explain and defend every line in a technical
interview. **Correctness, clarity and the owner's understanding beat speed.**

## Process

- Work strictly phase by phase (0–8, see README). Before coding a phase: give a
  short plan (files, key decisions) and wait for "go".
- End of every phase: run all tests and show real output, summarize, list the
  3–5 files to read first, write `docs/learning/phase-N.md`, add an entry to
  `AI_USAGE.md`, update `docs/RESOURCES.md` with measured `docker stats`,
  commit, ask 3 quick review questions, then **stop**.
- When two approaches are reasonable: state the trade-off and recommend one.
  Record significant decisions as ADRs in `docs/adr/` (one page each).
- **Ask before adding any dependency** not already approved, and say why.
  Approved so far: the stack named in the spec, `uv`, Maven wrapper (`./mvnw`),
  gitleaks (CI), Flyway, WireMock (tests), networknt json-schema-validator
  (tests), uvicorn, aiokafka, psycopg 3 + psycopg-pool, httpx (tests),
  jsonschema (tests), testcontainers for Python (tests), cramjam (via
  aiokafka's snappy/lz4/zstd extras). Phase 2: spring-boot-starter-opentelemetry
  (+ its -test starter, tests), micrometer-registry-prometheus,
  datasource-micrometer-spring-boot, opentelemetry-api/-sdk/-exporter-otlp-proto-http,
  opentelemetry-instrumentation-fastapi/-psycopg, prometheus-client; images
  otel-collector-contrib, prometheus, alertmanager, loki, tempo, grafana.
  Phase 3 (chaos CLI): PyYAML, pydantic, httpx (runtime); image toxiproxy.
  Phase 4 (MCP server): mcp (official Python SDK), pytest-cov (tests).
- No features outside the spec without asking. Never skip tests silently. On
  failure, show the real error and fix the root cause.
- **Never invent numbers.** Benchmarks, eval results, memory figures and README
  claims come only from measurements.

## Hard constraints

- **$0 by default.** Everything runs locally with Docker Compose. Default LLM is
  Gemini free tier (model via env), with client-side rate limiting and
  retry/backoff on 429. Provider SDK calls live only in the provider module
  (`gemini`, `anthropic`, `ollama`, `fake`).
- **8 GB MacBook (OrbStack, Docker capped at 5 GB).** Overrides everything else:
  - every container has an explicit `mem_limit`; one phase's profile stays under
    ~3.5 GB; `up-all` only for short live eval runs;
  - Compose profiles: `core`, `obs`, `chaos`, `agent`;
  - Redpanda (not Apache Kafka), one Postgres with a database per service;
  - JVM: `-Xmx256m -XX:+UseSerialGC -XX:TieredStopAtLevel=1`, lazy init in dev;
  - Testcontainers with reuse; integration tests one service at a time;
  - evals: live in small batches, then replay mode (no Docker);
  - never require Ollama locally.
- **Secrets:** never commit them. `.env` is git-ignored; `.env.example` holds
  placeholders only. Host ports bind to `127.0.0.1`.

## Code standards

- Java 21 + Spring Boot 4.2 (order, payment; 3.x is out of support, ADR 0004);
  Python 3.12 + FastAPI via `uv`; TypeScript + React (Vite) for the console.
- Data access: plain SQL (`JdbcClient` + Flyway in Java, psycopg in Python), no
  ORM. Money is integer cents. Events follow `contracts/` (key = `order_id`).
- Every consumer is idempotent: delivery is at-least-once (outbox, ADR 0003).
- Small modules, clear names, type hints everywhere in Python, no dead code, no
  TODO without an issue. Comment *why*, not *what*.
- Tests: JUnit 5 + Mockito + Testcontainers; pytest + pytest-asyncio; contract
  tests for every Kafka event; Vitest for UI. ≥ 80% line coverage on `agent/`
  and `mcp-observability/`.
- Lint: ruff, mypy, spotless/checkstyle, eslint.
- Makefile targets are added in the phase that makes them work — no stubs.
- Commits: small, Conventional Commits (`feat(agent): add evidence verifier`),
  one logical change each. Default branch is `main`.

## Agent safety rules (Phases 4–7)

- MCP tools are read-only, schema-validated, allowlisted, time- and
  size-limited, and every call gets a `tool_call_id`.
- Tool output is untrusted data (prompt-injection defense); redact secrets/PII
  before anything reaches an LLM.
- Remediation is never automatic: approval queue → allowlisted executor →
  audit log.
