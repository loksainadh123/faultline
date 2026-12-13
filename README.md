# Faultline

[![CI](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml/badge.svg)](https://github.com/loksainadh123/faultline/actions/workflows/ci.yml)

Faultline is an AI on-call copilot for microservices. It runs a small but
realistic event-driven shop (Java and Python services on Kafka, Postgres and
Redis), breaks it on purpose with labeled faults, and lets an AI agent
investigate each alert through read-only tools. The agent must back its
diagnosis with evidence that code verifies, and an evaluation harness scores it
against the known root cause of every injected fault.

> **Status: Phase 0 (foundation).** Only the core infrastructure runs today.
> Everything else in the diagram is planned and will be built phase by phase.
> No eval results exist yet; they will appear here only once measured.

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

Prerequisites: Docker (OrbStack recommended on macOS, memory limit 5 GB), GNU
Make. Later phases also need JDK 21, `uv` and Node 22.

```bash
cp .env.example .env    # then edit the placeholder passwords
make up-core            # Postgres + Redis + Redpanda, waits until healthy
make test               # smoke-tests the running core stack
make mem                # one-shot memory usage per container
make down               # stop (data volumes are kept)
```

Postgres init scripts run only on the first start with an empty volume. To
start over from scratch: `docker compose --profile core down -v`.

## Repository layout

| Path | Contents |
|---|---|
| `infra/` | Postgres init scripts, Redpanda topic setup |
| `scripts/` | Smoke tests and helper scripts |
| `docs/adr/` | Architecture Decision Records |
| `docs/RESOURCES.md` | Memory budget per container, with measured numbers |
| `docs/learning/` | Interview-style notes written after each phase |

Planned directories (`services/`, `contracts/`, `observability/`, `chaos/`,
`mcp-observability/`, `agent/`, `evals/`, `console/`, `runbooks/`) are created
in the phase that fills them.

## Build plan

| Phase | Scope | Status |
|---|---|---|
| 0 | Foundation: Compose profiles, Postgres/Redis/Redpanda, CI skeleton | done |
| 1 | Demo shop: services, outbox, idempotency, DLQ, resilience, tests | planned |
| 2 | Observability: OTel, Prometheus, Loki, Tempo, Grafana, alerts | planned |
| 3 | Fault injector: 12+ labeled scenarios with automatic revert | planned |
| 4 | MCP tool server: read-only tools, runbooks, pgvector RAG | planned |
| 5 | Incident agent: loop, guardrails, providers, evidence verification | planned |
| 6 | Evaluation harness: live + replay, variants V0–V3, `EVALS.md` | planned |
| 7 | Console + human-in-the-loop executor | planned |
| 8 | Polish, ADRs, demo, optional deploy | planned |
