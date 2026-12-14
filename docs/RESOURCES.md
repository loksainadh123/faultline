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

## Phase 1: `core` profile under load (measured)

Measured 2026-12-13 on the same laptop and OrbStack VM as Phase 0. k6 sent
2 orders/s for 3 minutes (`make load DURATION=3m`, 361 orders, 0 failed) and
`make mem` sampled every container 8 times, about 20 s apart, during the run.
Values are the range seen. The stack had already handled about 400 orders
before the run, so the JVMs were warm.

| Container | `mem_limit` | Measured under load | CPU | Notes |
|---|---|---|---|---|
| payment-service | 448 MiB | 330–332 MiB | 3–10% | `-Xmx256m`, SerialGC, C1 only. Lettuce (Redis) adds Netty and Reactor threads, which is why it is bigger than order-service. At a 384 MiB limit it ran at 83%, so the limit was raised |
| order-service | 384 MiB | 244–253 MiB | 2–7% | same JVM flags |
| redpanda | 768 MiB | 145–153 MiB | 2–7% | `--memory=512M` for Seastar; far below it at this rate |
| inventory-service | 128 MiB | 47–57 MiB | 1–9% | uvicorn, one worker, pool of up to 5 connections |
| postgres | 256 MiB | 52–55 MiB | 2–7% | four service databases in use |
| notification-service | 96 MiB | 44–45 MiB | 1–20% | |
| payment-provider-sim | 96 MiB | 34–43 MiB | 1–21% | 34 MiB in 7 of 8 samples, one spike to 43 MiB |
| load-generator (k6) | 128 MiB | 13–14 MiB | 1–2% | only runs during `make load` |
| redis | 96 MiB | 6–8 MiB | 0–3% | short-lived per-order locks only |
| redpanda-init | 64 MiB | — | — | one-shot job |
| **Total** | **2,464 MiB** | **922–952 MiB** | | sum of the 9 running containers in each sample |

The CPU column is per-sample `docker stats` CPU and spikes with whatever
happened in that second; it is a rough indication, not a profile.

What this says:

- `core` uses about 0.9 GiB at this load against 2.4 GiB of limits, well
  inside the ~3.5 GB budget. That leaves room to add `obs` in Phase 2.
- The JVMs hold most of the memory, and their usage is nearly flat under load:
  heap is capped by `-Xmx` and the rest is metaspace, threads and code cache.
- payment-service is the tightest at about 74% of its limit. It is the first
  limit to revisit if Phase 2's OpenTelemetry agent adds overhead.
- The Python services stay under 60 MiB each. payment-provider-sim keeps its
  idempotency keys in memory, but bounded at 50,000 (oldest dropped first),
  so it can't grow without limit.
- This is 2 orders/s on a laptop. It shows the stack fits, not how fast it is.

## Phase 2: `core` + `obs` under load (measured)

Measured 2026-12-14 on the same laptop and OrbStack VM (5228404736 bytes,
8 CPUs), with Grafana at its final 320m limit. `make up-obs`, then k6 at
2 orders/s for 3 minutes (361 requests, 0 failed), while every dashboard query
ran every 30 s (`scripts/check_dashboards.py`, standing in for someone
watching Grafana). `docker stats` sampled every container 8 times, 20 s apart.

| Container | `mem_limit` | Measured under load | Peak / limit | CPU | Notes |
|---|---|---|---|---|---|
| payment-service | 448 MiB | 374–376 MiB | 84% | 2–12% | +44 MiB since Phase 1 (tracing SDK, OTLP exporter). Flat: the heap is capped by `-Xmx` |
| order-service | 384 MiB | 287–290 MiB | 76% | 2–11% | +40 MiB since Phase 1, same reason |
| grafana | 320 MiB | 200–291 MiB | 91% | 1–27% | see below; raised from 256m in this phase |
| tempo | 256 MiB | 91–214 MiB | 84% | 0–3% | grows as blocks fill, then drops when one is flushed; 115 MiB of it is process memory, the rest page cache |
| redpanda | 768 MiB | 122–130 MiB | 17% | 1–9% | |
| otel-collector | 160 MiB | 82–92 MiB | 57% | 2–12% | `memory_limiter` at 120 MiB; reading log files adds page cache on start |
| loki | 192 MiB | 65–89 MiB | 47% | 1–4% | |
| prometheus | 256 MiB | 61–71 MiB | 28% | 0–5% | 3,769 head series (redpanda 2,481, payment 533, order 502, inventory 116, notification 60) |
| inventory-service | 128 MiB | 56–58 MiB | 46% | 2–25% | |
| postgres | 256 MiB | 56–58 MiB | 23% | 1–6% | |
| notification-service | 96 MiB | 53–54 MiB | 56% | 1–24% | |
| payment-provider-sim | 96 MiB | 34–35 MiB | 37% | 0–23% | |
| load-generator (k6) | 128 MiB | 12–21 MiB | 17% | 1–5% | only during `make load` |
| alertmanager | 48 MiB | 14–16 MiB | 34% | 0–3% | |
| redis | 96 MiB | 6–7 MiB | 7% | 0–2% | |
| redpanda-init | 64 MiB | — | — | — | one-shot job |
| **Total** | **3,504 MiB** long-running, 3,632 with k6 | **1,532–1,759 MiB** | | | sum of the 15 running containers in each sample |

What this says:

- `core` + `obs` uses about 1.6–1.7 GiB against 3.42 GiB of limits for the
  long-running containers. That is inside the ~3.5 GiB budget, but with little
  left: Phase 3's `chaos` profile (~0.2 GiB planned) does not fit on top
  without a change, to be planned then.
- The observability stack itself (collector, Prometheus, Alertmanager, Loki,
  Tempo, Grafana) used 0.51–0.72 GiB of its 1.2 GiB of limits.
- **Grafana grows into the room it gets.** At 256m, in three runs, it peaked at
  237–243 MiB, its cgroup peak equalled the limit and `memory.events` counted
  7,128 reclaims at the limit; its anonymous memory (which can't be reclaimed)
  reached 229 MiB, leaving ~27 MiB before an OOM kill. Two fixes were measured
  and made no difference, so neither was kept: `GOMEMLIMIT=200MiB` (it bounds
  only the main process; Grafana also runs a process per bundled datasource
  plugin) and disabling the 11 unused plugins. At 320m its anonymous memory was
  240 MiB, ~80 MiB from the limit. No container was OOM-killed in any run.
- A peak near the limit is not always danger: the collector's cgroup also
  peaked at its limit and Tempo's at 98%, but with page cache that the kernel
  reclaims. The number that matters is anonymous memory: collector 91 MiB of
  160, Tempo 115 MiB of 256.
- The Java services are now the tightest by design (84% and 76%), but flat.
  payment-service is 6 points below the MemoryNearLimit alert (90% for 5 min).
- Disk: images 7.0 GB, build cache 4.8 GB, volumes 0.4 GB with 24 h retention.
  Loki stops ingesting above 90% disk use (ADR 0006).

## Planned budget for later phases (not measured yet)

These are planning limits, replaced by measurements as each phase lands.
Phases 1 and 2 have landed; their rows point to the measured tables.

| Profile | Containers | Planned limits |
|---|---|---|
| core (Phase 1) | measured above | 2,464 MiB (2.4 GiB) |
| obs (Phase 2) | measured above | 1,232 MiB (1.2 GiB) |
| chaos (Phase 3) | Toxiproxy, fault injector | ~0.2 GiB |
| agent (Phases 4–7) | MCP server, agent, console | ~0.5 GiB |

`core` + `obs` together came out at 3.42 GiB of limits for the long-running
containers, just inside the per-task budget. If a measurement breaks the budget, the fix is proposed and agreed
before anything changes.
