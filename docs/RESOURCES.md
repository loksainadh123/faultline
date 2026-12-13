# Resource budget

Faultline must run on an 8 GB MacBook. Docker (OrbStack) is capped at 5 GB and
macOS, the editor, Claude Code and a browser need the rest. Rules:

- every container has an explicit `mem_limit` (the smoke test fails otherwise);
- one phase's profile stays under **~3.5 GB** of limits;
- the full stack (`up-all`) runs only for short live eval runs, or remotely.

`mem_limit` is a ceiling, not a reservation: a container that needs more is
killed (OOM), and one that needs less leaves the rest free. Measured numbers
below come from `make mem` (`docker stats`, which excludes the page cache).

## Phase 0: `core` profile (measured)

Measured 2026-12-13 on an Apple Silicon MacBook (8 GB), OrbStack with Docker VM
memory 5228404736 bytes (~4.9 GiB). The stack was idle after `make test`, sampled
4 times over about a minute; values are the range seen.

| Container | `mem_limit` | Measured (idle) | Notes |
|---|---|---|---|
| postgres (pg17 + pgvector) | 256 MiB | 18.9–19.4 MiB | `shared_buffers=64MB` is reserved address space; it fills as data is read |
| redis | 96 MiB | 5.1–5.9 MiB | `maxmemory 64mb` for data; the rest is headroom for the process |
| redpanda | 768 MiB | 101.6–105.0 MiB | Seastar is given `--memory=512M` and grows into it under load |
| redpanda-init | 64 MiB | — | one-shot job, exits after creating topics |
| **Total** | **1,184 MiB** | **~127–130 MiB** | |

Idle numbers say little about load. Phase 1 re-measures with the load generator
running, which is the number that matters.

## Phase 1: `core` profile (in progress, measured per slice)

| Container | `mem_limit` | Measured (idle) | Notes |
|---|---|---|---|
| order-service | 384 MiB | 234–242 MiB | Slice 1a, 2026-12-13: 3 samples about 10 s apart, after a few requests. `-Xmx256m`, SerialGC, C1 only; started in 1.6 s |
| payment-service | 448 MiB | 286 MiB just after start; 317 MiB after the live check | Slice 1b, 2026-12-13, one `docker stats` sample each. Same JVM flags; more than order-service because Lettuce (Redis) adds Netty and Reactor (50 threads vs 36). At 384 MiB it ran at 83% of its limit, so the limit was raised |
| payment-provider-sim | 96 MiB | 33–34 MiB | Slice 1b, 2026-12-13: one sample standalone, one in the stack. uvicorn, one worker |
| postgres / redpanda / redis | unchanged | 42 / 145 / 6.5 MiB | Same sample as payment-service, with all six containers running |
| inventory-service | 128 MiB | 46 MiB | Slice 1c, 2026-12-13, one sample after the live check (3 orders). uvicorn, one worker, pool of up to 5 connections |
| notification-service | 96 MiB | 45 MiB | Slice 1c, same sample |
| all 8 long-running core containers | 2,272 MiB of limits | ~903 MiB | Slice 1c, same sample: payment 323, order 243, redpanda 159, inventory 46, notification 45, postgres 45, provider-sim 34, redis 8 MiB |

The full Phase 1 table, measured with the load generator running, replaces
this section at the end of the phase.

## Planned budget for later phases (not measured yet)

These are planning limits, replaced by measurements as each phase lands.

| Profile | Containers | Planned limits |
|---|---|---|
| core (Phase 1) | infra above + order, payment (JVM, ~384 MiB each), inventory, notification, provider-sim (~128 MiB each), k6 (~128 MiB) | ~2.4 GiB |
| obs (Phase 2) | OTel Collector, Prometheus, Loki, Tempo, Grafana, Alertmanager | ~1.0 GiB |
| chaos (Phase 3) | Toxiproxy, fault injector | ~0.2 GiB |
| agent (Phases 4–7) | MCP server, agent, console | ~0.5 GiB |

`core` + `obs` together are planned at ~3.4 GiB, just inside the per-task
budget. If a measurement breaks the budget, the fix is proposed and agreed
before anything changes.
