# Faultline

[![CI](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml/badge.svg)](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml)

Faultline is an AI on-call copilot for microservices. It runs a small but
realistic event-driven shop (Java and Python services on Kafka, Postgres and
Redis), breaks it on purpose with labeled faults, and lets an AI agent
investigate each alert through read-only tools. The agent must back its
diagnosis with evidence that code verifies, and an evaluation harness scores it
against the known root cause of every injected fault.

> **Status: Phase 7 (console and human-approved remediation) done.** The shop runs end to end: five
> services on Redpanda, Postgres and Redis, a load generator and an end-to-end
> check. Every order can be followed through metrics, traces and logs in
> Grafana, six tested alerts are delivered by webhook to the agent, and deploys
> are recorded. 14 labeled fault scenarios break the shop on purpose, check
> that each fault had the effect its ground truth claims, and always revert.
> Eight read-only MCP tools give the agent its evidence. The agent groups
> alerts into incidents, investigates each one with an LLM under step, token
> and time budgets, and stores a structured diagnosis whose cited evidence code
> checks against the tool outputs. The evaluation harness recorded 28 live
> incidents (14 scenarios, twice each) and replays them against four agent
> variants with no stack running. With gemini-3.5-flash-lite (free tier), the
> agent found the root cause in 15/28 live runs. In replay, with no tools it
> found 2/28, with tools but no runbooks 9/28, and with runbook search 17/28.
> These are small samples with wide intervals; [`EVALS.md`](EVALS.md) has
> every number, how it was measured, and every failure. A React console shows
> each investigation step by step. When a diagnosis points at an app service
> with feature flags set, or at resource exhaustion, code proposes turning the
> flags off or a restart. Nothing runs until a person approves it in the
> console; a separate executor on the host then runs it, and every step is in
> an append-only audit log.

## Target architecture

```mermaid
flowchart LR
  subgraph shop["Demo shop (core)"]
    order[order-service<br/>Java] -->|orders.created| kafka[(Redpanda<br/>Kafka API)]
    kafka --> payment[payment-service<br/>Java]
    payment -->|payments.*| kafka
    kafka --> inventory[inventory-service<br/>Python]
    kafka --> notification[notification-service<br/>Python]
    payment --> provider[payment-provider-sim]
    order & payment & inventory & notification --> pg[(Postgres<br/>db per service)]
    payment --> redis[(Redis)]
  end
  shop -->|metrics, logs, traces| obs["Observability (obs)<br/>OTel, Prometheus, Loki, Tempo, Grafana"]
  obs -->|alert webhook| agent["Incident agent (agent)"]
  agent -->|read-only tools| mcp[MCP server] --> obs
  chaos["Fault injector (chaos)"] -->|labeled faults| shop
  agent --> console[Console + approvals]
  chaos -. ground truth .-> evals[Eval harness]
  agent -. diagnoses .-> evals
```

## Quickstart (what works today)

Prerequisites: Docker (OrbStack recommended on macOS, memory limit 5 GB) and
GNU Make. Running the test suites on the host also needs JDK 21 and `uv`; the
stack itself builds inside Docker. The console needs Node 22.13 or later.

```bash
cp .env.example .env    # then edit the placeholder passwords
make up-core            # build and start the core stack, wait until healthy
make test-infra         # smoke-test the running stack
make load               # k6: 2 orders/s for 1 minute (RATE=, DURATION=)
make test-e2e           # follow one order through every service
make mem                # one-shot memory usage per container
make down               # stop (data volumes are kept)
```

With observability (1.5–1.7 GiB in use under load, `docs/RESOURCES.md`):

```bash
make up-obs             # core stack plus collector, Prometheus, Alertmanager, Loki, Tempo, Grafana
make test-obs           # follow one order through traces, logs and metrics; run every dashboard query
make test-alerts        # stop a service, wait for the page at the agent's webhook, then the resolve
make deploy SERVICE=order-service   # redeploy one service, recorded in the deploy log and Grafana
```

With fault injection (`docs/learning/phase-3.md`, ADR 0007):

```bash
make up-chaos           # obs stack plus Toxiproxy in front of Postgres and Redis
make test-chaos-wiring  # check every proxy route and runtime flag reload
make chaos              # list the scenarios
make chaos SCENARIO=redis-down   # run one: baseline, inject, check signals, revert, check recovery
make test-chaos         # run all 14 in a row (about an hour); SCENARIOS="a b" picks some
```

Each run writes a record to `.chaos/runs/`. From the `chaos/` directory,
`uv run chaos status` shows any active fault, and `uv run chaos revert`
undoes it if a run was killed.

With the MCP tool server (1.7–1.8 GiB in use under load,
`docs/learning/phase-4.md`, ADRs 0009 and 0010):

```bash
make up-agent           # obs stack plus the MCP server on :8087, then index the runbooks
make test-mcp-live      # call every tool over HTTP; check the database roles and the concurrency cap
make index-runbooks     # re-embed runbooks/*.md after editing one (only changed sections)
```

With the incident agent (128 MiB; 1.8–1.9 GiB in use for `core` + `obs` +
`agent` under load, `docs/learning/phase-5.md`, ADRs 0011–0013):

```bash
make up-agent           # also starts the agent on :8086; Alertmanager posts to it
make test-agent-live    # post a synthetic alert, wait for the stored investigation, check grouping
make test-agent         # the agent's unit, store and API tests; every model is faked
```

The agent uses `LLM_PROVIDER` from `.env`: `gemini` (default, free tier,
`GEMINI_API_KEY`), `anthropic` or `ollama`, or `fake`, which answers from a
script and needs no key (CI uses it). `GET /incidents` and
`GET /incidents/{id}` on :8086 show what it found.

Runbook search uses Gemini embeddings when `GEMINI_API_KEY` is set in `.env`,
and otherwise set `EMBEDDING_PROVIDER=hashing`: a keyword fallback that needs
no key and finds the right runbook less often (ADR 0010).

Grafana is at http://localhost:3000 (dashboards open read-only without a
login; the admin password is `GRAFANA_ADMIN_PASSWORD` in `.env`). Prometheus
is at :9090, Alertmanager at :9093, the MCP server at :8087 and the agent at
:8086, all bound to 127.0.0.1.

With the evaluation harness (`docs/learning/phase-6.md`, ADRs 0014–0016):

```bash
make eval-smoke         # replay every recorded incident with the scripted fake model (no stack, no key)
make eval-replay VARIANTS=V3   # score variants on the recorded incidents with the model in .env (no stack)
make eval-report        # write EVALS.md (REPORTS="a.json b.json" picks the reports)
make up-eval            # chaos stack plus the MCP server, for recording new incidents
make eval-live SCENARIOS="redis-down" RUNS=1   # inject, investigate, record a fixture, revert
```

Replay stops at a spent free-tier quota and continues with
`make eval-replay RESUME=<report>`.

With the console and remediation (`docs/learning/phase-7.md`, ADR 0017). The
console and the executor run on the host, next to `make up-agent`:

```bash
make console            # http://127.0.0.1:5173: incidents, investigations, approvals, eval reports
make executor           # runs the actions a person approved (Ctrl-C to stop)
make test-remediation-live   # propose, approve and run a flag change end to end (LLM_PROVIDER=fake)
make test-console       # the console's Vitest tests (no stack needed)
```

The executor connects as its own database role, `executor_svc`, whose
password is `EXECUTOR_DB_PASSWORD` in `.env`. There is no login: the name an
operator types is recorded with the decision, and everything binds to
127.0.0.1. The console's Grafana links open Explore, which needs a Grafana
sign-in.

`make test` runs every service's own test suite (unit, integration and
contract tests against real Postgres and Redpanda in Testcontainers) and the
alert rules', the chaos CLI's, the MCP server's, the agent's, the eval harness's and the console's tests. It doesn't need the stack, and it runs one service
at a time to fit in memory.
`make help` lists every target.

Postgres init scripts run only on the first start with an empty volume. To
start over from scratch: `docker compose --profile core down -v`.

## Repository layout

| Path | Contents |
|---|---|
| `services/` | order-service and payment-service (Java), payment-provider-sim, inventory-service and notification-service (Python) |
| `contracts/` | JSON Schemas and examples for every Kafka event, and the HTTP contracts between services |
| `loadgen/` | k6 load script |
| `infra/` | Postgres init scripts and deploy log schema, Redpanda topic setup, Toxiproxy proxies, configs for the collector, Prometheus (with alert rules and their tests), Alertmanager, Loki, Tempo and Grafana (with dashboards) |
| `chaos/` | Fault injector CLI (Python, `uv`), its tests, and the 14 scenario files with their ground truth |
| `mcp-observability/` | MCP tool server (Python, `uv`): eight read-only tools, the runbook indexer, and their tests |
| `agent/` | Incident agent (Python, `uv`): LLM providers, the investigation loop, the evidence verifier, alert grouping, remediation proposals and the approval queue, its store and API, the host-side executor, and their tests |
| `console/` | Incident console (React, TypeScript, Vite): incident list and detail, approvals, eval reports, and its Vitest tests |
| `evals/` | Eval harness (Python, `uv`): variants, live recording, replay, scoring, the report; recorded incidents in `evals/fixtures/`, result files in `evals/reports/`, the runbook index snapshot in `evals/runbook-index/` |
| `EVALS.md` | Evaluation results, generated by `make eval-report` |
| `runbooks/` | Ten runbooks, one per failure category, indexed for `search_runbooks` |
| `topology.yaml` | The shop's dependency graph, served by `get_service_topology` |
| `scripts/` | Smoke tests for the stack, observability, alerting, deploys and chaos wiring; end-to-end check; `deploy.sh`; shared helpers |
| `docs/adr/` | Architecture Decision Records |
| `docs/RESOURCES.md` | Memory budget per container, with measured numbers |
| `docs/learning/` | Interview-style notes written after each phase |

## Build plan

| Phase | Scope | Status |
|---|---|---|
| 0 | Foundation: Compose profiles, Postgres/Redis/Redpanda, CI skeleton | done |
| 1 | Demo shop: services, outbox, idempotency, DLQ, resilience, tests | done |
| 2 | Observability: OTel, Prometheus, Loki, Tempo, Grafana, alerts, deploy log | done |
| 3 | Fault injector: 14 labeled scenarios, checked runs, automatic revert | done |
| 4 | MCP tool server: read-only tools, runbooks, pgvector RAG | done |
| 5 | Incident agent: loop, guardrails, providers, evidence verification | done |
| 6 | Evaluation harness: live + replay, variants V0–V3, `EVALS.md` | done |
| 7 | Console + human-in-the-loop executor | done |
| 8 | Polish, ADRs, demo, optional deploy | planned |
