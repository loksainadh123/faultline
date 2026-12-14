# Phase 3: Fault injection, learning notes

## What we built

A fault injector that breaks the running shop on purpose, one labeled scenario
at a time, checks that the fault really had the effect it claims, and always
undoes it (ADR 0007). Each scenario carries its ground truth: the root-cause
service, a category and the signals it should cause. Phases 4–7 score the
incident agent against that ground truth.

```mermaid
flowchart LR
  cli[chaos CLI on the host] -->|toxics, enable/disable| tp[Toxiproxy]
  cli -->|error rate, latency| sim[provider-sim config API]
  cli -->|rename .chaos/flags/svc.json| flags[(flag files)]
  cli -->|deploy.sh --flag| deploy[deploy log]
  tp --> pg[(Postgres: orders, inventory)] & redis[(Redis)]
  flags -->|polled every second| svcs[services' planted bugs]
  cli -->|PromQL signal checks| prom[Prometheus]
  cli --> rec[(.chaos/runs/*.json)]
```

| Piece | Where | What it shows |
|---|---|---|
| Scenario schema | `chaos/src/chaos/scenario.py` | strict pydantic models; revert must undo inject exactly |
| Run loop | `chaos/src/chaos/runner.py` | baseline, inject, signals, revert (always), recovery, record |
| Signals | `chaos/src/chaos/signals.py` | nine symptoms as PromQL, alert thresholds over 1-minute windows |
| Actions | `chaos/src/chaos/actions.py`, `stack.py` | Toxiproxy, provider, flags, deploy/rollback, restart |
| Planted bugs | `stock_checks.py` (inventory), `Receipts.java` and `HttpClientsConfig.java` (payment), `OrderService.schemaVersion` (order), `consumer._hold_for_digest` (notification) | real code, off unless a flag is on |
| Scenarios | `chaos/scenarios/*.yaml` | 14 faults across 9 categories, 2 with red herrings |
| Make targets | `make chaos SCENARIO=…`, `make test-chaos` | one scenario, or all in a row; CI runs two |

| Scenario | Root cause | Category |
|---|---|---|
| db-latency-orders | order-service-db | dependency_latency |
| redis-down | redis | dependency_down |
| provider-errors | payment-provider-sim | external_provider_degraded |
| provider-slow-breaker | payment-provider-sim | external_provider_degraded |
| bad-deploy-npe | payment-service | bad_deploy |
| memory-leak-inventory | inventory-service | resource_exhaustion |
| pool-exhaustion-inventory | inventory-service | resource_exhaustion |
| cpu-hog-inventory | inventory-service | resource_exhaustion |
| poison-messages | order-service | poison_message |
| consumer-stall-notification | notification-service | consumer_stall |
| misconfigured-timeout | payment-service | config_error |
| cascading-inventory-slow | inventory-service | cascading_failure |
| red-herring-deploy | payment-provider-sim (a harmless notification-service deploy as noise) | external_provider_degraded |
| red-herring-warnings | order-service-db (a flood of harmless inventory warnings as noise) | dependency_latency |

## Key concepts

**Ground truth is the point.** An agent's diagnosis can only be scored if the
right answer is known in advance. So a fault is not just "break something":
it is a file that says what will break, how to undo it, and what the right
diagnosis is.

**Check that the fault happened.** A scenario whose fault silently had no
effect would score the agent against a wrong answer. `chaos run` waits for
the expected signals and fails if they don't show up within 300 s. This caught
real problems: a circuit breaker that never opened (a bug, fixed), and a
memory leak that never got killed (swap, ADR 0008).

**A clean baseline first.** A run waits until every signal is clear, traffic
is arriving and no alert is pending or firing, and then for 60 s more. Without
that, a service still warming up (a cold JVM's first slow requests) showed up
as a fault that hadn't been injected yet.

**Always revert, even after a crash.** The revert steps are written to
`.chaos/state.json` before the first change. The run reverts in `finally`,
also on Ctrl-C and SIGTERM, and `chaos revert` replays the saved steps if the
process died. Revert keeps the state file if any step fails, so nothing is
forgotten.

**Faults that look real.** Flags and planted code have ordinary names
(`new_receipt_format`, `reservation_cache_kb`, `Receipts`) because the agent
reads deploy logs and stack traces. Service logs say how many flags are set,
never which. A deploy carrying a fault goes through `deploy.sh`, so it is a
row in the deploy log like any release.

**Red herrings.** Real incidents have noise. Two scenarios add an unrelated
change at the same time as the real fault: a harmless deploy, or a flood of
warnings. The agent has to tell correlation from cause.

**Runtime flags without restarts.** Each service polls its JSON file once a
second and keeps the last good values if the file is broken. The injector
replaces the file whole, by rename, and the directory (not the file) is
mounted, because a single-file bind mount keeps pointing at the old inode.

**Toxiproxy is a TCP proxy, so it is protocol-blind.** It can add latency,
cut a connection or limit bandwidth for Postgres and Redis alike, with no
change to the services. Only the connections routed through it can be
broken: Kafka is not.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Toxiproxy only in chaos mode | testing the proxy path in `core` | no extra hop or container outside chaos runs |
| Planted bugs in service code | services stay free of fault code | faults the agent sees as real code paths, stack traces and logs |
| Flag files, not admin endpoints | per-request control, remote use | no write API on any service |
| CLI on the host | a containerised injector | no Docker socket in a container, simple to run and debug |
| Checked runs (baseline, signals, recovery) | speed: 2–8 minutes per scenario | evidence that each fault did what its ground truth says |
| CI runs two scenarios | coverage of all 14 on every push | the 30-minute job limit |
| No swap for any container (ADR 0008) | headroom for Grafana, which swapped | limits that are real caps; a leak ends in a visible OOM kill |

## What broke, and what it taught

Each of these came from a test or a live run, not from reading code.

- **A stale IP in the Redis client.** Restarting Toxiproxy gave it a new IP,
  and payment-service's Redis client (Lettuce) kept reconnecting to the old
  one. Proxies are now reloaded through Toxiproxy's API (`/populate`) instead
  of by a restart.
- **A test that passed for the wrong reason.** "Cutting Redis makes payment
  not ready" passed while payment was already not ready because of the stale
  IP. The smoke test now checks a service is ready *before* each cut.
- **A readiness check that hung.** With its database cut, order-service's
  readiness endpoint didn't answer 503, it just didn't answer. The test treats
  "no 200 within 3 s" as not ready.
- **Logging set up too late.** The Python services configured logging at the
  end of `create_app`, so lines logged while the app was built were lost.
- **The shop sold out.** At 2 orders/s the 1,000 seeded units per SKU lasted
  about 20 minutes. Out-of-stock orders never reach the provider, which hid
  provider faults. Seed is now a million.
- **A circuit breaker that couldn't see a slow provider.** Each slow charge
  timed out once, then got 409 "in progress" answers, which the breaker
  counted as healthy (about 30% failures, never open). A 409 now counts as a
  failure.
- **The laptop slept mid-run.** Consumers missed their session timeout, the
  group rebalanced and the next commit raised `CommitFailedError`, which killed
  the consumer task. It is now logged and consuming goes on: the message is
  redelivered and handling is idempotent.
- **Swap hid an OOM.** The memory leak sat at 90% of its limit while the
  kernel swapped the leaked pages out, so the container was never killed.
  Docker allows as much swap as the memory limit by default. Every container
  now has `memswap_limit` equal to `mem_limit` (ADR 0008).
- **A red herring that never appeared.** red-herring-warnings passed its checks,
  but the warnings it promised were never logged: Redis was the real fault,
  and without Redis no payment reached inventory, where the warnings are. The
  checks only cover the expected signals, so only reading the logs caught it.
  The real fault is now a slow orders database, which keeps orders flowing.
- **A memory check that fired on a healthy service.** With swap off, the
  leak is killed within one scrape of crossing 90%, so the check missed it
  (last reading 88%). Lowering it to 80% then fired on payment-service at
  rest: a JVM sits flat at about 84% of its limit. Memory pressure now means
  near the limit *and* still climbing (over 80% and more than 8 MiB of growth
  in a minute), tested with promtool against the measured leak curve and a
  flat 84% JVM.

## Measured in this phase

Laptop only (Apple Silicon, 8 GB, OrbStack). Each scenario ran live under
k6 at 2 orders/s; numbers come from the run records in `.chaos/runs/`. "First
seen" is seconds after injection; the peak is the highest value seen, per
service. Recovery is from the revert to every signal and alert being clear.

| Scenario | Signals: first seen (peak) | Recovery | Whole run |
|---|---|---|---|
| bad-deploy-npe | error_rate 15 s (payment 100%); consumer_lag 50 s (payment 89) | 26 s | 2.6 min |
| cascading-inventory-slow | p99_latency 20 s (inventory 4.97 s); error_rate 25 s (payment 18%); consumer_lag 50 s (payment 71) | 52 s | 2.8 min |
| consumer-stall-notification | consumer_lag 50 s (notification 59) | 21 s | 2.2 min |
| cpu-hog-inventory | p99_latency 5 s (inventory 0.50 s); cpu_saturation 50 s (inventory 0.61 cores) | 306 s | 7.0 min |
| db-latency-orders | p99_latency 10 s (order 4.68 s); db_pool_saturation 112 s (order, 2 waiting) | 294 s | 7.8 min |
| memory-leak-inventory | memory_pressure 106 s (inventory 85%); service_down 121 s (OOM kill) | 41 s | 3.9 min |
| misconfigured-timeout | error_rate 10 s (payment 12%); consumer_lag 35 s (payment 61) | 32 s | 2.6 min |
| poison-messages | dlq_growth 5 s (payment 42 in a minute); error_rate 30 s (payment 50%) | 301 s | 6.6 min |
| pool-exhaustion-inventory | db_pool_saturation 10 s (inventory, 4 waiting); p99_latency 25 s (inventory 4.11 s) | 302 s | 6.5 min |
| provider-errors | error_rate 25 s (payment 5.8%) | 72 s | 2.7 min |
| provider-slow-breaker | circuit_breaker_open 30 s (payment); error_rate 30 s (payment 16%) | 62 s | 2.6 min |
| red-herring-deploy | error_rate 30 s (payment 8.0%) | 62 s | 4.9 min |
| red-herring-warnings | p99_latency 5 s (order 4.70 s); db_pool_saturation 96 s (order, 1 waiting) | 317 s | 7.9 min |
| redis-down | error_rate 30 s (payment 46%); consumer_lag 56 s (payment 65) | 55 s | 2.9 min |

- All 14 back to back take about an hour (63 min of passing runs). Nine
  passed in one full run (`make test-chaos`); five were rerun after the fixes
  below, with the final code.
- Recoveries of about 5 minutes are the runs where an alert fired (latency,
  pool, DLQ): the alert rules look at 5-minute windows, so an alert clears
  only once the fault's data has aged out of its window. Recovery waits for
  that, because the next run needs a quiet baseline.
- Where a symptom shows up is often not where the fault is. Redis, the
  provider and a slow inventory all surface as payment-service errors and
  lag; poison messages from order-service land in payment-service's DLQ.
  That is the agent's job in Phase 5.
- Memory, with swap off: the whole chaos-mode stack used 1.7 GiB under load
  against 3.42 GiB of limits, and nothing was OOM-killed except on purpose
  (`docs/RESOURCES.md`).

**The laptop itself can break a run.** During the full run, macOS had 8.6 of
its 10 GB swap in use and moved 1.6 GiB in and out per minute: a browser and
other apps competed with the Docker VM. Both JVMs then paused for 1–3 s at the
same moments (heap 52 MiB, so not the code), order-service's p99 kept
spiking, and three scenarios never got a clean baseline. With those apps
closed, swap activity dropped to near zero and the reruns passed. Live runs
need a quiet machine.

**Tempo was OOM-killed** six minutes into the full run, once swap was off.
It is one Go process, so `GOMEMLIMIT=200MiB` now makes its garbage collector
work harder before the 256 MiB cap. In the reruns its memory touched the cap
(page cache, reclaimed) and it was not killed.

## Likely interview questions

**How do you know your fault injection works?**
Each run checks it. The expected signals must appear within 300 s or the run
fails, and the run record keeps when each one appeared and its peak value.
Recovery is checked the same way after the revert. That is how two scenarios
were found broken (a breaker that never opened, a leak that was never
killed).

**What happens if the injector crashes mid-fault?**
The revert steps were written to disk before the first change, so
`chaos revert` undoes the fault later. Ctrl-C and SIGTERM run the revert
directly. A failed revert step keeps the state file, so nothing is silently
left broken.

**Why plant bugs in the services instead of only breaking infrastructure?**
Many real incidents are code: a bad deploy, a leak, a config mistake. If
every fault were infrastructure, the agent could learn "it's always the
database". Planted bugs produce real stack traces, real deploy-log rows and
real resource curves.

**How do you stop the agent from cheating?**
Fault names don't give the answer away: flags and code have ordinary names,
logs don't list flag names, and the ground truth lives in `chaos/`, which the
agent's tools must never be able to read (read-only, allowlisted tools are
Phase 4's job).

**Why is a red herring useful in an eval?**
It tests reasoning, not pattern matching. A deploy just before an outage is
suspicious, but here it is innocent; the agent must check whether the
deployed service is actually in the failing path.

**Why did you turn off swap for containers?**
A memory limit should mean something. With swap, a leaking container slows
down quietly instead of being killed, and the memory budget is really twice
the limits. Without swap, a leak ends in an OOM kill: a clear signal
(`up == 0`) that is easy to alert on and easy to diagnose.

## What would change at 100× scale

- **Chaos as a platform:** a tool like Chaos Mesh or AWS Fault Injection
  Service, with scoped blast radius, approvals and automatic stop conditions
  on SLO burn, instead of a CLI on a laptop.
- **Flags from a flag service** (with audit and access control), not files.
- **Game days** run against staging with real traffic patterns, and in
  production only behind error budgets.
- **Network faults** at the service mesh (Envoy fault filters) instead of a
  proxy per connection.
- **Scenario checks that cover the noise too**, so a red herring that fails to
  appear fails the run.
