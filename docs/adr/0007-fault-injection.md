# 0007. Fault injection: Toxiproxy, flag files and a host CLI, with ground truth

- Status: Accepted
- Date: 2026-12-14

## Context

The incident agent (Phases 4–7) is scored against faults whose root cause is
known. So faults must be injected on purpose, each with a label saying what
broke, and every fault must be undone afterwards, even if the injector crashes.
Faults come in two kinds: a dependency misbehaving (a slow database, Redis
gone, a failing provider) and a bug in a service's own code (a crash after a
deploy, a leak, a stalled consumer). Everything has to fit the laptop budget
and must not change how the stack behaves when no fault is active.

## Decision

- **Dependencies: Toxiproxy, only in chaos mode.** `docker-compose.chaos.yml`
  (used by `make up-chaos`) routes three connections through it: order-service
  and inventory-service to Postgres (one proxy each) and payment-service to
  Redis. Without that file the services talk to their dependencies directly.
  The provider simulator has its own config API for errors and latency.
- **Code faults: planted bugs behind runtime flags.** Each service polls
  `.chaos/flags/<service>.json` once a second. The injector replaces the file
  whole, by rename, so a service never reads half a file. Every planted bug is
  off unless its flag is on. A fault "shipped in a deploy" goes through
  `scripts/deploy.sh --flag`, so it appears in the deploy log like a real
  release.
- **Disguised names.** Flags and planted code are named like ordinary features
  (`new_receipt_format`, `reservation_cache_kb`, `Receipts`). The agent reads
  the deploy log and stack traces, so a name like `chaos_npe` would hand it
  the answer.
- **Scenarios are data.** One YAML file per scenario: inject steps, revert
  steps, and the ground truth (root-cause service, category, expected
  signals). The schema is strict, and a scenario does not load unless its
  revert steps undo exactly its inject steps.
- **The injector is a CLI on the host** (`uv run chaos`, `make chaos`). It is
  not a container, and no service gets an admin endpoint.
- **A run is checked, not assumed.** `chaos run` waits for a healthy, quiet
  baseline (60 s clear), injects, waits for the expected signals (PromQL, the
  alert thresholds over 1-minute windows), always reverts, waits for recovery,
  and writes a record to `.chaos/runs/`. The revert steps are written to
  `.chaos/state.json` before the first change, so `chaos revert` can finish
  the job after a crash.

## Consequences

- Without chaos mode there is no proxy hop and no extra container. The flag
  hooks still run, but they only check the flags, which are all off.
- Every scenario is reproducible and reviewable as a file, and the run record
  is the evidence that the fault had the effect its ground truth claims.
- Planted bugs are real code in the services. Each has a test that turns its
  flag on (every other test runs with all flags off), and each is documented
  in its module as planted.
- Flags take effect within about a second, without a restart. The memory leak
  is the exception: the leaked memory is only freed by a restart, so that
  scenario's revert restarts the service.
- Toxiproxy covers only the three routed connections. Kafka traffic is not
  proxied, so broker faults are out of scope for now.
- The flag directory is mounted read-only into the services. Anyone who can
  write it on the host can turn on a planted bug, which is acceptable for a
  local demo. In production, flags would come from a flag service with access
  control.

## Alternatives considered

- **Pumba or Chaos Mesh.** Pumba needs the Docker socket, and Chaos Mesh needs
  Kubernetes. Neither can plant a code bug, and both are a heavier dependency
  than one 32 MiB proxy.
- **Flags as environment variables.** Changing one needs a restart. That
  creates its own signal (a restart) and hides a fault that "starts at
  14:02".
- **An admin HTTP endpoint per service.** That gives every service a write API
  that changes its behavior: attack surface that would need authentication,
  for a feature a file does safely.
- **Inject without checking.** It is cheaper, but a scenario whose fault
  silently had no effect would score the agent against a wrong answer. Two
  scenarios failed their first checked run for that reason
  (provider-slow-breaker, memory-leak-inventory). A third,
  red-herring-warnings, passed although its red herring never appeared: the
  checks cover the expected signals, not the noise, and only reading the logs
  caught it (docs/learning/phase-3.md).
