# Phase 0: Foundation, learning notes

## What we built

- A Docker Compose stack with a `core` profile: **Postgres 17 + pgvector**,
  **Redis 8**, **Redpanda** (Kafka API), and a one-shot `redpanda-init` job that
  creates four topics.
- Database-per-service isolation inside one Postgres: five databases, five login
  roles, `CONNECT` revoked from `PUBLIC`, passwords required on every TCP
  connection.
- A `Makefile` as the single entry point (`up-core`, `test`, `mem`, `lint`,
  `logs`, `down`).
- `scripts/smoke-core.sh`: 21 checks covering *behaviour*, not just "is it up":
  isolation, auth, Redis policy, topic layout, a produce/consume round trip, and
  a check that every container has a memory limit.
- CI: lint, a gitleaks secret scan over the full history, and a job that boots
  `core` on a GitHub runner and runs the same smoke test.
- Measured memory: about 130 MiB idle for the whole core stack
  (`docs/RESOURCES.md`).

## Key concepts

**Compose profiles.** A service tagged `profiles: [core]` only starts when that
profile is enabled. This is how an 8 GB laptop runs one slice at a time.

**`mem_limit` is a ceiling, not a reservation.** The kernel's cgroup kills a
container that goes over its limit (OOM kill). It doesn't pre-allocate memory.
Limits make failures local and visible: one leaking service dies instead of
starving the laptop. Phase 3 has a memory-leak scenario that relies on exactly
this.

**Healthchecks vs "running".** A running container is not necessarily ready.
`make up-core` uses `--wait`, which blocks until every healthcheck passes.

**Postgres init gotchas (both found by testing in this phase):**
1. `/docker-entrypoint-initdb.d` runs *only when the data volume is empty*.
   Changing the init script does nothing until you recreate the volume.
2. During init, the image runs a temporary server on the Unix socket only. A
   healthcheck over the socket could report "ready" mid-init, so ours checks
   over TCP (`-h 127.0.0.1`).
3. By default the image *trusts* loopback TCP connections inside the container,
   with no password needed. Our smoke test caught this ("wrong password is
   rejected" failed). Fix: `POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256`.

**Kafka listeners and advertised addresses.** A client first contacts any
broker (bootstrap), then gets back the address each broker *advertises* and
connects there. Containers and the host reach Redpanda by different names, so
there are two listeners: `redpanda:9092` (internal) and `localhost:19092`
(host). Advertise the wrong address and clients connect once, then fail.

**Partitions and consumer groups.** A topic with 3 partitions lets up to 3
consumers in one group share work, with each partition read by exactly one
consumer. Ordering is guaranteed only *within* a partition, so later we key
messages by `order_id` to keep one order's events in order.

**Redis `noeviction`.** With `allkeys-lru`, a full Redis silently deletes keys.
For idempotency keys, silent deletion means a retried payment could be charged
twice. `noeviction` makes writes fail loudly instead, which we can alert on.

**One-shot jobs vs `up --wait`.** `--wait` treats *any* exited container as a
failure, even one that exited with code 0. Whether it fails depends on timing
(the first run passed, the second failed). We fixed it by running the job with
`docker compose run --rm` first and starting long-running services separately.
Lesson: rerun things; one green run proves little.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Redpanda instead of Apache Kafka | the reference implementation | ~100 MiB idle; same client libraries (ADR 0001) |
| One Postgres, DB per service | independent scaling and failure | one server process instead of five, still enforced isolation (ADR 0002) |
| Redpanda dev mode (no fsync) | durability on crash | speed and low resource use; fine locally |
| Redis without persistence | keys survive restart | simplicity; idempotency also needs a DB-level guard (Phase 1) |
| Smoke test in bash | a test framework | zero dependencies; runs in CI and locally |

## Likely interview questions

**Why one Postgres container if you preach database-per-service?**
Ownership is about who can read and write the data, not about how many
processes run. Each service has its own database and role, and the others
literally cannot connect. The cost is shared fate, which I accept locally and
would remove in production with one instance per service.

**What does `mem_limit` do when exceeded?**
The kernel OOM-kills the container. Docker reports exit code 137 and
`OOMKilled: true`. It's a ceiling, so unused memory stays free.

**Why turn off topic auto-creation?**
A producer that typos a topic name would silently create a topic nobody
consumes, and messages vanish. Failing fast turns a silent data-loss bug into
an immediate error.

**Why 3 partitions?**
They allow up to 3 parallel consumers per group. Partition count limits
consumer parallelism, and increasing it later reshuffles key-to-partition
mapping, which breaks per-key ordering. So you choose it deliberately up front.

**How do you keep secrets out of git?**
`.env` is git-ignored and only `.env.example` with placeholders is committed.
Compose fails fast with `${VAR:?}` if a variable is missing. CI runs gitleaks
over the full history.

**Your test passed once, then the same command failed. What happened?**
A race: `up --wait` checked the one-shot init container, and the result
depended on whether the job had already exited. I fixed the structure (run the
job explicitly) rather than adding a retry, and verified it with three warm
runs and one cold run.

## What would change at 100× scale

- **Kafka:** a managed or multi-broker cluster (3+ brokers, replication factor
  3, `min.insync.replicas=2`, `acks=all`), partition counts sized to peak
  consumer parallelism, and topic config managed as code (Terraform or an
  operator) instead of a shell script.
- **Postgres:** one instance per service (for example RDS) with read replicas,
  PgBouncer for connection pooling (60 shared connections would be the first
  thing to break), automated backups and point-in-time recovery.
- **Redis:** a replicated or clustered setup, with persistence decided per use
  case.
- **Secrets:** a secrets manager (AWS Secrets Manager or Vault) with rotation,
  not `.env` files.
- **Infrastructure:** Kubernetes or ECS instead of Compose, with resource
  requests/limits playing the role `mem_limit` plays here.
