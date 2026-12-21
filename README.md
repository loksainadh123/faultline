# Faultline

[![CI](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml/badge.svg)](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml)

Faultline is an AI on-call copilot for microservices. It runs a small but
realistic event-driven shop (Java and Python services on Kafka, Postgres and
Redis), breaks it on purpose with 14 labeled faults, and lets an AI agent
investigate each alert through eight read-only tools. The agent must back its
diagnosis with evidence that code checks against the tool outputs. A fix is only
proposed: a person approves it in a console, a separate executor runs it, and
every step lands in an append-only audit log. An evaluation harness scores the
agent against the known root cause of every injected fault, live and in replay.
Everything runs locally with Docker Compose on an 8 GB laptop, and the default
model is Gemini's free tier.

![Faultline live demo: bad deploy, investigation, evidence verification, human-approved fix and recovery](docs/assets/demo.gif)

[Two-minute demo script and recording notes](docs/DEMO.md). Live browser capture;
waiting periods are cut. The model’s incorrect first category and reduced
confidence are shown as recorded.

## Results

Measured with `gemini-3.5-flash-lite` on the free tier, on 28 recorded
incidents (14 scenarios, twice each). Every number, how it was measured, and
every failed run is in [`EVALS.md`](EVALS.md).

| What | Result |
|---|---|
| Root cause right (service and category), live, the deployed agent (V3) | 15/28, 54% [36%–70%] |
| Same, in replay: alert text only, no tools (V0) | 2/28, 7% [2%–23%] |
| Same, in replay: tools, no runbooks (V1) | 9/28, 32% [18%–51%] |
| Same, in replay: tools and runbook search (V2) | 17/28, 61% [42%–76%] |
| Same, in replay: V2 plus evidence verification and topology (V3) | 17/28, 61% [42%–76%] |
| Red herrings resisted (a recent deploy or noisy warnings that are not the cause) | 4/4 in every variant |
| Time from first alert to diagnosis, live (median / p90) | 99 s / 131 s |
| Cost | $0 on the free tier; $0.042 per incident at list price |
| Memory, full stack under load (`core` + `obs` + `agent`) | 1,827–1,888 MiB in use, 3,568 MiB of limits |

Brackets are 95% Wilson intervals: with 28 runs they are wide, and V2 and V3
are not distinguishable. Tools are what moves the score, then runbooks.
Evidence verification does not raise it; it flags quotes that are not in the
cited tool output, so a person knows which diagnoses to distrust. The memory
figures are from [`docs/RESOURCES.md`](docs/RESOURCES.md).

## Architecture (as built)

```mermaid
flowchart LR
  subgraph shop["Demo shop (profile core)"]
    order[order-service<br/>Java] -->|orders.created| kafka[(Redpanda<br/>Kafka API)]
    kafka --> payment[payment-service<br/>Java]
    payment -->|payments.*| kafka
    kafka --> inventory[inventory-service<br/>Python]
    kafka --> notification[notification-service<br/>Python]
    payment --> provider[payment-provider-sim]
    order & payment & inventory & notification --> pg[(Postgres<br/>db per service)]
    payment --> redis[(Redis)]
  end
  shop -->|metrics, logs, traces| obs["Observability (obs)<br/>OTel collector, Prometheus,<br/>Loki, Tempo, Grafana"]
  obs -->|Alertmanager webhook| agent["Incident agent (agent)<br/>FastAPI, LLM loop"]
  agent <-->|LLM calls, redacted| llm[(Gemini free tier<br/>or Claude, Ollama, fake)]
  agent -->|read-only MCP tools| mcp["MCP server (agent)"] --> obs
  mcp --> pg
  subgraph host["On the host"]
    chaos[Fault injector CLI]
    console[Console<br/>React, Vite]
    executor[Executor]
    evals[Eval harness]
  end
  chaos -->|faults: deploys, flags, Toxiproxy, provider| shop
  console -->|incidents, approve or reject| agent
  executor -->|claims approved actions,<br/>writes the audit log| pg
  executor -->|flag change or restart| shop
  chaos -. ground truth .-> evals
  agent -. diagnoses .-> evals
```

The agent never changes the system. It proposes `unset_flags` or
`restart_service` from fixed rules, and only the executor, a separate host
process with its own database role and no model in it, runs what a person
approved ([ADR 0017](docs/adr/0017-human-approved-remediation.md)). The
security model is in [`docs/SECURITY.md`](docs/SECURITY.md).

## Quickstart

Prerequisites: Docker (OrbStack recommended on macOS, memory limit 5 GB), GNU
Make, `uv` and Node 22.13 or later. The test suites also need JDK 21; the
stack itself builds inside Docker.

```bash
cp .env.example .env            # set the passwords and GEMINI_API_KEY (no key: LLM_PROVIDER=fake, EMBEDDING_PROVIDER=hashing)
make up                         # shop, observability, MCP server and agent; waits until healthy
make console                    # in a second terminal: http://127.0.0.1:5173
make executor                   # in a third: runs what a person approves (Ctrl-C to stop)
make chaos SCENARIO=bad-deploy-npe   # break the shop, wait for the signals, revert, check recovery
make eval                       # score agent variants V0–V3 on the recorded incidents (no stack)
make down                       # stop; data volumes are kept
```

`make chaos` with no `SCENARIO` lists all 14 with their ground truth. Faults
on a database or Redis connection go through Toxiproxy, which needs
`make up-chaos` instead of `make up`. `make eval` replays 28 incidents for
four variants with the model in `.env`, one model call per agent step (805 calls in
the last full replay); on the free tier it can stop at the daily quota, and
`make eval-replay RESUME=<report>` continues the next day. `make eval-smoke`
replays every incident with a scripted model, with no key and no quota.

## More commands

`make help` lists every target. The ones you will use most:

| Area | Commands |
|---|---|
| Stack | `make up-core`, `make up-obs`, `make up-chaos` (adds Toxiproxy), `make up-eval` (chaos without the agent container), `make load RATE=2 DURATION=1m`, `make mem`, `make logs SERVICE=<name>` |
| Faults | `make chaos`, `make test-chaos` (all 14, about an hour); from `chaos/`, `uv run chaos status` and `uv run chaos revert` undo a killed run |
| Agent | `make index-runbooks` after editing a runbook; `GET /incidents` on :8086 |
| Evals | `make eval-live SCENARIOS="redis-down" RUNS=1` (needs `make up-eval`), `make eval-replay VARIANTS=V3`, `make eval-report` (writes `EVALS.md`) |
| Deploys | `make deploy SERVICE=order-service VERSION=1.2.0`: recorded in the deploy log and as a Grafana annotation |
| Tests | `make test` (every suite, one service at a time, no stack), `make lint`, `make audit` (OSV dependency scan) |
| Live checks | `make test-infra`, `test-e2e`, `test-obs`, `test-alerts`, `test-deploy`, `test-mcp-live`, `test-agent-live`, `test-remediation-live`, `test-chaos-wiring` |

Grafana is at http://localhost:3000 (dashboards open without a login; Explore
needs the admin password from `.env`). Prometheus is at :9090, Alertmanager
at :9093, the MCP server at :8087 and the agent at :8086, all bound to
127.0.0.1. Postgres init scripts run only on a first start with an empty
volume; to start over, `docker compose --profile core down -v`.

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
| `evals/` | Eval harness (Python, `uv`): variants, live recording, replay, scoring, the report; recorded incidents in `evals/fixtures/`, result files in `evals/reports/` |
| `runbooks/` | Ten runbooks, one per failure category, indexed for `search_runbooks` |
| `topology.yaml` | The shop's dependency graph, served by `get_service_topology` |
| `scripts/` | Smoke tests, the end-to-end check, `deploy.sh`, database setup, the SBOM helper for `make audit` |
| `docs/` | [ADRs](docs/adr/README.md), [demo script](docs/DEMO.md), [security model](docs/SECURITY.md), [memory budget](docs/RESOURCES.md), and notes written after each phase in `docs/learning/` |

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
| 8 | Security pass, README, demo script; no cloud deploy ([ADR 0018](docs/adr/0018-no-cloud-deploy.md)) | done |
