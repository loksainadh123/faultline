# Resource budget

Faultline must run on an 8 GB MacBook. Docker (OrbStack) is capped at 5 GB and
macOS, the editor, Claude Code and a browser need the rest. Rules:

- every container has an explicit `mem_limit` (the smoke test fails otherwise);
- one phase's profile stays under **~3.5 GB** of limits;
- the full stack (`up-all`) runs only for short live eval runs, or remotely.

`mem_limit` is a ceiling, not a reservation: a container that needs more is
killed (OOM), and one that needs less leaves the rest free. That holds only
because every container also sets `memswap_limit` to the same value; Docker
otherwise allows as much swap again (ADR 0008, since Phase 3). Measured numbers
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

## Phase 3: `core` + `obs` + `chaos` under load (measured)

Measured 2026-12-14 on the same laptop and OrbStack VM (5228404736 bytes,
8 CPUs), after the first two budget changes below (Tempo's `GOMEMLIMIT` came
later, see "Through the 14 scenarios"). `make up-chaos` from scratch,
a one-minute warm-up at 10 orders/s, then k6 at 2 orders/s for 3 minutes
(361 requests, 0 failed, p95 23.4 ms) while every dashboard query ran every
30 s. `docker stats` sampled every container 8 times, 20 s apart. After the
run, each container's cgroup was read for swap, OOM kills and anonymous
memory.

| Container | `mem_limit` | Measured under load | Peak / limit | Anonymous memory after the run | Notes |
|---|---|---|---|---|---|
| payment-service | 448 MiB | 374–377 MiB | 84% | 375 MiB | flat, as in Phase 2 |
| order-service | 384 MiB | 284–290 MiB | 76% | 284 MiB | |
| grafana | 320 MiB | 274–283 MiB | 88% | 275 MiB | the tightest: ~45 MiB from an OOM kill, see below |
| redpanda | 768 MiB | 139–141 MiB | 18% | 139 MiB | |
| loki | 192 MiB | 114–136 MiB | 71% | 93 MiB | the rest is page cache |
| tempo | 256 MiB | 111–122 MiB | 48% | 112 MiB | |
| otel-collector | 160 MiB | 75–93 MiB | 58% | 84 MiB | |
| postgres | 256 MiB | 80–84 MiB | 33% | 27 MiB | |
| prometheus | 256 MiB | 59–72 MiB | 28% | 66 MiB | |
| inventory-service | 128 MiB | 60–63 MiB | 50% | 58 MiB | |
| notification-service | 96 MiB | 53–54 MiB | 56% | 52 MiB | |
| payment-provider-sim | 96 MiB | 33–37 MiB | 38% | 33 MiB | |
| load-generator (k6) | 64 MiB | 13–19 MiB | 30% | — | only during `make load` and chaos runs; was 128m |
| alertmanager | 48 MiB | 13–16 MiB | 33% | 12 MiB | |
| toxiproxy | 32 MiB | 7.5–8.6 MiB | 27% | 7 MiB | chaos mode only |
| redis | 64 MiB | 5–6 MiB | 9% | 5 MiB | was 96m, `maxmemory` 64mb → 32mb; it held 1.1 MiB and 0 keys under load |
| redpanda-init | 64 MiB | — | — | — | one-shot job |
| **Total** | **3,504 MiB** long-running, 3,568 with k6 | **1,726–1,770 MiB** | | | sum of the 16 running containers in each sample |

Every container: 0 bytes of swap, 0 OOM kills.

Two changes in this phase, both measured first and agreed before they were
made:

- **No swap (ADR 0008).** Before it, under the same load, Grafana held
  25–53 MiB in swap at its 320 MiB limit and Loki 3 MiB; after a long session
  of chaos runs Redpanda held 96 MiB. The memory-leak scenario sat at 90% of
  its limit without being killed, because the kernel swapped the leak out.
  Now `memswap_limit` equals `mem_limit` everywhere, and the smoke tests check
  it.
- **The budget during a chaos run.** Toxiproxy (32 MiB) brought the
  long-running limits to 3,536 MiB, and k6 (128 MiB), which every chaos run
  starts, to 3,664 MiB, 80 MiB over 3.5 GiB (3,584 MiB). k6 never used more
  than 21 MiB in any measurement and Redis held about 1 MiB, so k6 went to
  64m and Redis to 64m: 3,568 MiB with k6 running.

What this says:

- The whole chaos-mode stack uses about 1.7 GiB against 3.42 GiB of limits
  (3.48 GiB with k6). The six obs containers used 0.66–0.69 GiB.
- **Grafana is the one to watch.** Without swap, its 275 MiB of anonymous
  memory leaves about 45 MiB before an OOM kill. It wasn't killed in this
  run or during the full run of all 14 scenarios (below). If it ever is,
  ServiceDown doesn't cover it (Grafana is not scraped), so the place to see
  it is `docker ps` or its cgroup's `oom_kill` count.
- The memory alert (MemoryNearLimit, 90% for 5 minutes) watches the four app
  services only; their highest ratio over the run was payment-service at 84%.

### Through the 14 scenarios

The table above is steady load. The scenarios push harder: errors make large
trace spans and log lines, and two scenarios fill memory or CPU on purpose.
After each set of runs every container's cgroup was read for OOM kills:

- **Full run of all 14** (`make test-chaos`, 75 min): **Tempo was OOM-killed**
  six minutes in (exit 137, `OOMKilled=true`) and stayed down, as its restart
  policy is `no`. In Phase 2 it had peaked at 245 of 256 MiB with swap
  available. It is one Go process, so it now runs with
  `GOMEMLIMIT=200MiB`: its garbage collector works harder near 200 MiB
  instead of the kernel killing it at 256. No other container was killed.
- **Rerun of five scenarios** with `GOMEMLIMIT` set (22 min): no OOM kill
  anywhere, apart from the memory-leak scenario's own kill of
  inventory-service (counted by its run, and cleared by its restart). Tempo's
  cgroup touched its 256 MiB limit and reclaimed page cache; its anonymous
  memory was 133 MiB. Grafana's was 246 MiB of 320.

**The Mac matters as much as the limits.** During the full run, macOS had
8.6 of its 10 GB swap in use and moved about 1.6 GiB in and out per minute
(`vm_stat`): a browser and other apps (about 5.8 GB together) competed with the
OrbStack VM (about 4 GB). Inside the VM every process then stalled at once:
both JVMs had 1–3 s garbage-collection pauses with only about 52 MiB of heap
in use, and order-service's p99 spiked for 25 minutes. With those apps
closed, macOS swapped out nothing in most minutes of the rerun. The
container limits can't protect against the host swapping the whole VM, so
live chaos runs and evals need the other apps closed.

## Phase 4: `core` + `obs` + `agent` under load (measured)

Measured 2026-12-14 on the same laptop and OrbStack VM (5228404736 bytes,
8 CPUs), with the same method as Phase 3:
- `make down`, then `make up-agent` from scratch;
- a one-minute warm-up at 10 orders/s;
- k6 at 2 orders/s for 3 minutes (360 requests, 0 failed, p95 26.2 ms);
- every dashboard query every 30 s (6 rounds);
- every MCP tool once a minute (3 rounds of `scripts/check_mcp_tools.py`,
  each with ten runbook searches through Gemini);
- `docker stats` for every container 8 times, 20 s apart.

After the run, each container's cgroup was read for swap, OOM kills,
anonymous memory and its peak since it started.

| Container | `mem_limit` | Measured under load | Anonymous memory after the run | cgroup peak since start | Notes |
|---|---|---|---|---|---|
| payment-service | 448 MiB | 363–367 MiB | 362 MiB | 426 MiB | |
| order-service | 384 MiB | 279–280 MiB | 279 MiB | 339 MiB | |
| grafana | 320 MiB | 270–276 MiB | 260 MiB | 320 MiB | still the tightest: 60 MiB of anonymous headroom |
| redpanda | 768 MiB | 166–170 MiB | 165 MiB | 350 MiB | |
| tempo | 256 MiB | 104–129 MiB | 137 MiB | 239 MiB | `GOMEMLIMIT=200MiB` |
| loki | 192 MiB | 76–114 MiB | 102 MiB | 191 MiB | |
| otel-collector | 160 MiB | 87–92 MiB | 81 MiB | 160 MiB | |
| postgres | 256 MiB | 75–80 MiB | 29 MiB | 192 MiB | |
| **mcp-observability** | **96 MiB** | **55–70 MiB** | **79 MiB** | **96 MiB** | new in this phase; see below |
| prometheus | 256 MiB | 59–66 MiB | 64 MiB | 116 MiB | |
| inventory-service | 128 MiB | 58–59 MiB | 68 MiB | 110 MiB | |
| notification-service | 96 MiB | 53–55 MiB | 64 MiB | 96 MiB | |
| payment-provider-sim | 96 MiB | 33–34 MiB | 46 MiB | 62 MiB | |
| alertmanager | 48 MiB | 13–16 MiB | 12 MiB | 42 MiB | |
| load-generator (k6) | 64 MiB | 13–14 MiB | — | — | only during `make load` |
| redis | 64 MiB | 5–8 MiB | 5 MiB | 23 MiB | |
| runbook-indexer | 96 MiB | — | — | — | one-shot job; peak RSS 54 MiB (hashing), 62 MiB (Gemini), measured in 4c |
| redpanda-init | 64 MiB | — | — | — | one-shot job |
| **Total** | **3,568 MiB** long-running, 3,632 with k6 | **1,723–1,807 MiB** | | | sum of the 16 running containers in each sample |

Every container: 0 bytes of swap, 0 OOM kills.

What this says:

- The whole stack, with the MCP server, uses about 1.7–1.8 GiB against
  3.48 GiB of limits.
- **A cgroup's peak counts page cache.** That is why several peaks equal
  their limit (Grafana, the collector, notification-service and the MCP
  server) with no OOM kill: the kernel reclaimed the cache. Anonymous
  memory, which can't be reclaimed without swap, is the number that decides
  an OOM kill.
- **The MCP server** used 55–70 MiB under this load. Afterwards its
  anonymous memory was 79 MiB of 96, more than the 67 MiB measured after
  the concurrency burst in 4c. Python's allocator often keeps freed memory
  instead of returning it to the kernel, which would explain this. A longer
  run would be needed to rule out a slow leak, and none has been done.
  Two earlier measurements in 4c bear on this:
  - Before the concurrency cap, an 8-way burst of large calls took the
    cgroup to 96 MiB, with 75 MiB anonymous and no OOM kill.
  - With the cap, 65 calls fired at once all completed in 11 s, after 307
    retries on 503. The docker stats peak was 82.2 MiB.
- **The budget with k6.** The `agent` profile adds 96 MiB, so `core` + `obs`
  + `agent` comes to 3,568 MiB of long-running limits. That is inside
  3.5 GiB (3,584 MiB). With k6 running it is 3,632 MiB, 48 MiB over. These
  are sums of limits, not measurements: k6 used 13–14 MiB. No limit was
  changed. A fix is proposed at the end of this phase, to be agreed before
  anything changes.
- **The Mac.** macOS swapped in about 125 MiB a minute during the run and
  swapped out nothing (`vm_stat`). The JVMs' p95 stayed at 26 ms, so the
  host's swap didn't stall the VM, unlike the first full chaos run in
  Phase 3.

## Phase 5: `core` + `obs` + `agent` with a held fault and a live investigation (measured)

Measured 2026-12-15 on the same laptop and OrbStack VM, with Redpanda's new
limit (576 MiB, `--memory=384M`; it was 768 MiB and 512M) and the agent at
128 MiB. The stack was started with `make up-agent`. The method:
- k6 at 2 orders/s for the whole run;
- after one minute, `chaos inject provider-errors` (the payment provider fails
  50% of charges) was left on until the agent had finished investigating;
- that took 384 s from the injection: Prometheus' 2-minute `for:`,
  Alertmanager's grouping, the agent's 30 s settle, then a 50 s investigation
  with Gemini (9 model steps, 8 tool calls);
- then `chaos revert`;
- `docker stats` for every container every 20 s (18 samples), and each
  cgroup read for swap, OOM kills, anonymous memory and peak at the end.

| Container | `mem_limit` | Measured | Anonymous memory after the run | cgroup peak since start | Notes |
|---|---|---|---|---|---|
| payment-service | 448 MiB | 362–366 MiB | 365 MiB | 403 MiB | |
| order-service | 384 MiB | 276–285 MiB | 275 MiB | 384 MiB | |
| grafana | 320 MiB | 240–249 MiB | 235 MiB | 320 MiB | |
| **redpanda** | **576 MiB** | **148–157 MiB** | **145 MiB** | **400 MiB** | lowered in this phase; see below |
| tempo | 256 MiB | 119–156 MiB | 143 MiB | 219 MiB | |
| loki | 192 MiB | 65–113 MiB | 96 MiB | 192 MiB | |
| postgres | 256 MiB | 95–105 MiB | 30 MiB | 160 MiB | now also hosts the agent's database |
| otel-collector | 160 MiB | 82–91 MiB | 84 MiB | 160 MiB | |
| **agent** | **128 MiB** | **64–76 MiB** | **71 MiB** | **109 MiB** | new in this phase; one investigation during the run |
| prometheus | 256 MiB | 62–73 MiB | 57 MiB | 134 MiB | |
| mcp-observability | 96 MiB | 61–71 MiB | 61 MiB | 96 MiB | |
| inventory-service | 128 MiB | 58–70 MiB | 58 MiB | 114 MiB | |
| notification-service | 96 MiB | 53–64 MiB | 53 MiB | 96 MiB | |
| payment-provider-sim | 96 MiB | 34–44 MiB | 33 MiB | 76 MiB | |
| load-generator (k6) | 64 MiB | 14–27 MiB | — | — | only during the run |
| alertmanager | 48 MiB | 14–20 MiB | 13 MiB | 48 MiB | |
| redis | 64 MiB | 5–9 MiB | 5 MiB | 25 MiB | |
| **Total** | **3,504 MiB** long-running, 3,568 with k6 | **1,810–1,898 MiB** | | | sum of the 17 running containers in each sample |

Every container: 0 bytes of swap, 0 OOM kills.

What this says:

- **The budget fits again.** With the agent, `core` + `obs` + `agent` would
  have been 3,696 MiB of long-running limits. Lowering Redpanda by 192 MiB
  brings it to 3,504 MiB, and to 3,568 MiB with k6: under 3.5 GiB
  (3,584 MiB). These are sums of limits; what was in use is 1.8–1.9 GiB.
- **Redpanda after the cut** used 148–157 MiB, with 145 MiB anonymous. Its
  cgroup peak of 400 MiB includes page cache (Phase 4: 350 MiB at the old
  limit). It never came near 576 MiB, but this was one 9-minute run at
  2 orders/s, not a soak test.
- **The agent** idles at about 64 MiB. It reached 76 MiB in `docker stats`
  during the investigation and a cgroup peak of 109 MiB (page cache
  included; 71 MiB anonymous afterwards). That leaves 19 MiB under the limit
  at the peak. A second earlier run on the same container (the provider-errors
  `chaos run`, 225 s, no investigation) measured 64–65 MiB with an 84 MiB peak.
- **The Mac.** macOS reported 4.1–4.2 GiB of its 5 GiB swap file in use
  throughout (`sysctl vm.swapusage`), with other applications open. The
  per-minute swap-in rate was not recorded this time.

## Phase 6: `up-eval` (`core` + `obs` + `chaos` + the MCP server) during live evals (measured)

Live evals need the fault injector and the MCP tools together. All four
profiles would be 3,600 MiB of limits with k6, over the budget. `make up-eval`
starts `core` + `obs` + `chaos` and only the MCP server from `agent`: the eval
harness runs the agent itself on the host, so an agent container would only
investigate the same alerts and spend the same model quota. That is
3,408 MiB of long-running limits, and 3,472 MiB while k6 runs: under 3.5 GiB
(3,584 MiB).

Two measurements on the same laptop and OrbStack VM:

**1. The live batch, 2026-12-15.** 27 runs over about 5 hours (the 28th
was rerun later, after a restart), each a baseline, an injected fault, a live
V3 investigation, the sweep, then the revert and recovery. `docker stats`
sampled throughout: 264 samples. The highest total was **2,105 MiB**. The
largest containers at their highest: payment-service 394 MiB, order-service
298, grafana 256, redpanda 235, tempo 207, loki 180, postgres 137,
inventory-service 110. The per-sample file was deleted later
with the scratch files, so only these figures remain.

**2. A short run, 2026-12-20** (`make up-eval`, then `make chaos
SCENARIO=provider-errors` with its 2 orders/s of traffic; no model calls).
`docker stats` every 20 s for the 3 minutes of the run (8 samples), and
`docker inspect` for OOM kills afterwards.

| Container | `mem_limit` | Measured |
|---|---|---|
| payment-service | 448 MiB | 282–326 MiB |
| grafana | 320 MiB | 259–273 MiB |
| order-service | 384 MiB | 255–266 MiB |
| redpanda | 576 MiB | 200–249 MiB |
| tempo | 256 MiB | 134–168 MiB |
| postgres | 256 MiB | 47–106 MiB |
| otel-collector | 160 MiB | 68–89 MiB |
| inventory-service | 128 MiB | 56–72 MiB |
| loki | 192 MiB | 42–71 MiB |
| notification-service | 96 MiB | 55–62 MiB |
| prometheus | 256 MiB | 55–62 MiB |
| mcp-observability | 96 MiB | 55–56 MiB |
| payment-provider-sim | 96 MiB | 33–48 MiB |
| load (k6) | 64 MiB | 13–21 MiB |
| toxiproxy | 32 MiB | 8–20 MiB |
| alertmanager | 48 MiB | 14–17 MiB |
| redis | 64 MiB | 5–9 MiB |
| **Total** | **3,472 MiB** with k6 | **1,685–1,812 MiB** |

No container was OOM-killed or restarted; every swap limit equals the memory
limit.

What this says:

- **The containers fit with room to spare:** at most 2,105 MiB in use over
  5 hours, against 3,472 MiB of limits.
- **The Mac is the tighter limit.** During the 5-hour batch, macOS swap grew
  from 3.5 GB to 8.07 GB (`sysctl vm.swapusage`), and afterwards order-service
  stayed slow until the stack was restarted (see
  `docs/learning/phase-6.md`). During the 3-minute run swap went from 6.69 to
  7.87 GB, with other applications open. Rules for long live batches:
  restart the stack every few hours, and run memory-leak-inventory last.
- **Replay needs none of this.** Scoring variants on recorded incidents runs
  with no containers.

## Phase 7: `up-agent` with the console and the executor (measured)

Phase 7 adds no container. The console (Vite's dev server) and the executor run
on the host (ADR 0017). They count against the Mac's 8 GB, not against the
5 GB Docker VM.

Measured 2026-12-20 on the same laptop. `make up-agent` was running with
`LLM_PROVIDER=fake`, `make executor` and the console were running with an
incident page open (polling every 5 s), and k6 sent 2 orders/s for 200 s.
`docker stats` sampled every container 8 times, 20 s apart.

| Container | `mem_limit` | Measured |
|---|---|---|
| payment-service | 448 MiB | 353–361 MiB |
| order-service | 384 MiB | 275–279 MiB |
| grafana | 320 MiB | 240–257 MiB |
| tempo | 256 MiB | 108–190 MiB |
| redpanda | 576 MiB | 164–177 MiB |
| otel-collector | 160 MiB | 79–101 MiB |
| loki | 192 MiB | 73–98 MiB |
| postgres | 256 MiB | 63–91 MiB |
| agent | 128 MiB | 64–80 MiB |
| inventory-service | 128 MiB | 57–72 MiB |
| notification-service | 96 MiB | 55–70 MiB |
| prometheus | 256 MiB | 56–68 MiB |
| mcp-observability | 96 MiB | 55–56 MiB |
| payment-provider-sim | 96 MiB | 33–35 MiB |
| load-generator (k6) | 64 MiB | 15–23 MiB |
| alertmanager | 48 MiB | 15–20 MiB |
| redis | 64 MiB | 6–8 MiB |
| **Total** | **3,568 MiB** with k6 | **1,827–1,888 MiB** |

The host processes, by macOS `footprint`. That figure counts compressed memory
too. Resident size (`ps` RSS) said 4–23 MB, because macOS had 8.2 of its 9 GB
of swap in use and had compressed most of their pages.

| Process | Footprint |
|---|---|
| Vite dev server (`node`) | 53 MB |
| its `npm run dev` parent | 19 MB |
| executor (`python`) | 37 MB |
| its `uv run` parent | 10 MB |

What this says:

- **The containers are where Phase 5 left them:** 1,827–1,888 MiB in use, against
  3,568 MiB of limits. No container was OOM-killed during the run.
- **The console and the executor add about 120 MB on the Mac.** Both can be
  stopped when no one is deciding.
- **Grafana was OOM-killed once this phase, outside the run above.** It
  happened while it was serving a page as the console's first Explore link was
  opened. Grafana had been up for 3 hours. Restarted, it sat at 277 MiB at once,
  and the same link peaked at 285 MiB without a kill. That is the headroom
  problem measured in Phases 2–5 (about 45 MiB left at 320 MiB). This phase made
  no change: raising the limit would put `core` + `obs` + `agent` over the
  budget, so that has to be proposed and agreed first. Grafana has no restart
  policy, so it stays down until `make up-obs` or `docker start`.

## Phase 8: `make up` after the hardening (measured)

Phase 8 adds no container and changes no limit. Nine containers lost every
Linux capability (`cap_drop: [ALL]`, `no-new-privileges`), the Java images
moved to Temurin 21.0.13.1, and Grafana got a restart policy. This run checks
that none of that moved memory.

Measured 2026-12-21 on the same laptop. `make up` was running with
`LLM_PROVIDER=gemini`, `make executor` and the console were running, and k6
sent 2 orders/s. `docker stats` sampled every container 8 times, 20 s apart.
The Toxiproxy container left over from an earlier `make up-chaos` was stopped
first, since `make up` doesn't start it.

| Container | `mem_limit` | Measured |
|---|---|---|
| payment-service | 448 MiB | 359–362 MiB |
| order-service | 384 MiB | 279–283 MiB |
| grafana | 320 MiB | 248–269 MiB |
| tempo | 256 MiB | 142–181 MiB |
| redpanda | 576 MiB | 103–152 MiB |
| loki | 192 MiB | 80–116 MiB |
| postgres | 256 MiB | 108–111 MiB |
| otel-collector | 160 MiB | 88–98 MiB |
| prometheus | 256 MiB | 72–85 MiB |
| agent | 128 MiB | 72–83 MiB |
| mcp-observability | 96 MiB | 66–76 MiB |
| notification-service | 96 MiB | 53–65 MiB |
| inventory-service | 128 MiB | 57–60 MiB |
| payment-provider-sim | 96 MiB | 35–47 MiB |
| load-generator (k6) | 64 MiB | 17–24 MiB |
| alertmanager | 48 MiB | 13–18 MiB |
| redis | 64 MiB | 5–6 MiB |
| **Total** | **3,568 MiB** with k6 | **1,833–1,936 MiB** (per sample) |

What this says:

- **Hardening costs no memory.** The total is within 50 MiB of Phase 7's
  1,827–1,888 MiB. Postgres and Tempo account for most of the difference, and
  they move that much between runs.
- **payment-service is at 81% of its limit**, as in Phase 7 (353–361 MiB):
  a JVM fills its heap before collecting. Grafana peaked at 269 of 320 MiB;
  since this phase it restarts by itself if it is OOM-killed.
- **The full demo stack stays under the 3.5 GiB budget**: 3,568 MiB of limits
  with k6, about 1.9 GiB in use.

## Planned budget for later phases (not measured yet)

These are planning limits, replaced by measurements as each phase lands.
Phases 1–8 have landed; their rows point to the measured tables.

| Profile | Containers | Planned limits |
|---|---|---|
| core (Phase 1) | measured above | 2,464 MiB (2.4 GiB); 2,368 MiB since Phase 3 shrank Redis and k6 |
| obs (Phase 2) | measured above | 1,232 MiB (1.2 GiB) |
| chaos (Phase 3) | measured above | 32 MiB (Toxiproxy; the injector runs on the host), and k6 during runs |
| agent (Phase 4) | measured above | 96 MiB (MCP server), and the 96 MiB indexer job while it runs |
| agent (Phase 5) | measured above | 128 MiB (the agent), paid for by Redpanda's 768 → 576 MiB |
| eval (Phase 6) | measured above | `core` + `obs` + `chaos` + the MCP server, no agent container: 3,408 MiB, 3,472 with k6 |
| agent (Phase 7) | measured above | no container: the console and the executor run on the host (about 120 MB there) |
| polish (Phase 8) | measured above | no container and no limit changed |

Since Phase 5 lowered Redpanda to 576 MiB, the sums of limits are:

| Profiles | Long-running | With k6 |
|---|---|---|
| `core` + `obs` + `chaos` | 3,312 MiB | 3,376 MiB |
| `core` + `obs` + `agent` | 3,504 MiB | 3,568 MiB |
| all four | 3,536 MiB | **3,600 MiB**, 16 MiB over the 3,584 MiB budget |

Short jobs (`redpanda-init`, the runbook indexer) are not in these sums: they
exit before anything else is busy. The Phase 6 eval runner needs `chaos` and
`agent` together, so Phase 6 must propose how to fit them, for example
stopping Grafana during live eval runs (−320 MiB, 3,280 MiB with k6). If a
measurement breaks the budget, the fix is proposed and agreed before anything
changes.
