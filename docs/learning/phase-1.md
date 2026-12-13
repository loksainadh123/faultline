# Phase 1: Demo shop, learning notes

## What we built

An event-driven shop with five services on Redpanda, Postgres and Redis.

```mermaid
sequenceDiagram
  participant C as client (k6)
  participant O as order-service
  participant K as Redpanda
  participant P as payment-service
  participant I as inventory-service
  participant S as provider-sim
  participant N as notification-service
  C->>O: POST /orders
  O->>O: order + outbox row, one transaction
  O-->>K: orders.created (relay)
  K->>P: OrderCreated
  P->>I: POST /reservations (all items or none)
  P->>S: POST /charges (Idempotency-Key: order-<id>)
  P->>P: payment + outbox row, one transaction
  P-->>K: payments.succeeded / payments.failed
  K->>O: PAID / FAILED
  K->>I: commit / release the reservation
  K->>N: one notification per event
```

| Service | Language | What it shows |
|---|---|---|
| order-service | Java 21, Spring Boot 4.2 | transactional outbox, `SKIP LOCKED` relay, idempotent status updates |
| payment-service | Java 21, Spring Boot 4.2 | three idempotency layers, Resilience4j retry and circuit breaker, DLQ, "unknown outcome" handling |
| payment-provider-sim | Python, FastAPI | an external API with idempotency keys and tunable latency, errors and declines (used by Phase 3) |
| inventory-service | Python, FastAPI | optimistic locking, all-or-nothing reservations, saga compensation |
| notification-service | Python, FastAPI | deduplication by `event_id` |

Plus: JSON Schema contracts with contract tests, a k6 load generator
(`make load`), and an end-to-end check (`make test-e2e`) that follows one
order through every service and checks that no order is stuck.

## Key concepts

**Transactional outbox (ADR 0003).** Writing to the database and to Kafka are
two separate systems, so "save, then publish" can lose the event if the
process dies in between. Instead, the service writes the event into an
`outbox` table in the *same* transaction as the business row, and a relay
publishes it later. The relay locks rows with `FOR UPDATE SKIP LOCKED`, so two
relays never publish the same batch at the same time. The price is
at-least-once delivery: a crash after publishing but before marking the row
sent publishes it again.

**At-least-once means every consumer must be idempotent.** Each service
handles a duplicate in its own way:

| Consumer | Duplicate guard |
|---|---|
| order-service | `UPDATE … WHERE status = 'PENDING'`: a second event changes nothing |
| payment-service | Redis lock, payment lookup, provider idempotency key, `UNIQUE(order_id)` |
| inventory-service | `status = 'RESERVED'` guard on commit and release |
| notification-service | `event_id` primary key with `ON CONFLICT DO NOTHING` |

**Why payment-service has a lock *and* a unique constraint.** The constraint
is what guarantees correctness: two payments for one order can't both be
saved. The Redis lock is an optimization that stops two workers from calling
the provider for the same order at the same time. If Redis is down, the lock
fails closed (it stops processing), because the provider's idempotency key is
what really prevents a double charge, and we don't want to lean on it more
than we need to.

**Unknown outcomes (ADR 0005).** A timeout doesn't mean "not charged". The
payment is marked FAILED only when we know no charge was made. Otherwise the
event is redelivered with backoff and the same idempotency key, so the
provider either replays its stored answer or makes the first charge.
`charge_attempts` records that a request was sent, so an open circuit breaker
can tell "never tried" (safe to fail) from "tried, no answer" (retry).

**Retry around a circuit breaker.** `Retry(CircuitBreaker(call))`: each retry
attempt is counted by the breaker, and once the breaker opens, the remaining
retries fail fast instead of hammering a dead provider. Only 5xx and I/O
errors count as breaker failures; a declined card is a valid answer from a
healthy provider.

**Dead-letter queue.** A malformed event can never succeed, so it goes
straight to `payments.dlq` (`PermanentException` is marked not retryable). A
transient failure is retried with exponential backoff for about 5 minutes,
then dead-lettered. Every failed attempt is logged, so a stuck payment is
visible to the on-call engineer and, later, to the agent.

**Optimistic locking (inventory).** Each stock row has a `version`. An update
says `WHERE sku = $1 AND version = $2`. Two requests that read the same
version both try; under READ COMMITTED the second waits for the first's row
lock, then re-checks its `WHERE` against the new row, finds the version
changed, and updates 0 rows. That request rolls back and retries with
jittered backoff. SKUs are always taken in sorted order, so two multi-item
orders can't deadlock.

**Saga compensation.** There's no distributed transaction across services.
Inventory reserves stock first; if the payment fails, the `PaymentFailed`
event makes inventory release it. Each step is local and has an undo step.

**Poison messages vs transient errors (Python consumers).** An unreadable
message will never become readable, so it's logged at ERROR and skipped (its
offset is committed). A database error will likely go away, so it's retried
forever with backoff. Doing it the other way round would either block a
partition forever on garbage or silently drop real events during an outage.

**A dead consumer must fail health checks.** If the consumer task crashes,
the HTTP server keeps answering, and the service looks healthy while
processing nothing. Both health endpoints now report DOWN, so an orchestrator
restarts it, and it's logged at CRITICAL.

**Contract tests.** The JSON Schemas in `contracts/` are the source of truth.
Producers check that what they actually publish validates against the schema.
Consumers parse the examples and ignore unknown fields (tolerant reader), so
a producer can add an optional field without breaking them. order-service's
contract test also checks that the validator rejects a broken event, so a
misconfigured validator can't pass everything silently.

**Mutation checks.** For each guarantee, we removed the code that provides it
(the `@Transactional`, the version check, the dedup key…) and confirmed a test
failed, then restored it. A test that still passes when its guarantee is gone
isn't testing that guarantee.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| Outbox instead of publishing directly | a little latency (relay poll), at-least-once instead of exactly-once | no lost or phantom events (ADR 0003) |
| Retry on the consumer thread | throughput while a message backs off | per-order ordering; an outage shows up as lag |
| Optimistic locking for stock | retries under heavy contention (503 after 8) | no long row locks, simple SQL |
| Unknown charge outcome → retry, then DLQ | orders can wait minutes in PENDING | nobody pays for a failed order (ADR 0005) |
| testcontainers-python without reuse | ~30 s per Python suite | real Postgres and Redpanda in every test |
| No reservation expiry | stock leaks if a payment is dead-lettered | stays within the spec; a realistic symptom for Phase 3 |

## Measured in this phase

From `docs/RESOURCES.md` and the k6 summaries, laptop only (Apple Silicon,
8 GB). These are small-load sanity numbers, not benchmarks.

- k6 at 2 orders/s for 3 minutes, run twice: 360 and 361 requests, 0 failed,
  p95 21.89 ms and 20.63 ms for `POST /orders`. That times only the order
  write, not the whole saga.
- After both runs, `make test-e2e` found no order stuck in PENDING. Of 755
  orders in the last 10 minutes, 747 were PAID and 8 FAILED with
  `CARD_DECLINED`, which comes from the simulator's default 2% decline rate.
  No reservation was left RESERVED.
- Memory under load: about 0.9 GiB for the whole `core` stack against
  2.4 GiB of limits (`docs/RESOURCES.md`).

## Likely interview questions

**Why not publish to Kafka inside the database transaction?**
Kafka isn't part of the transaction. If you publish first and the commit
fails, consumers see an order that doesn't exist. If you commit first and the
process dies before publishing, the event is lost. The outbox makes the event
part of the commit.

**Your relay can publish an event twice. Isn't that a bug?**
It's the price of at-least-once delivery, and every consumer is idempotent.
Exactly-once across a database and a broker would need distributed
transactions, which cost more than idempotent consumers.

**The provider times out. What does payment-service do?**
It doesn't know whether the card was charged, so it doesn't mark the payment
failed. It throws a transient exception, Kafka redelivers the event with
backoff, and the retry uses the same idempotency key, so the provider either
replays its first answer or makes the one and only charge. After about
5 minutes it goes to the DLQ for a human.

**Why does inventory use optimistic locking rather than `SELECT … FOR UPDATE`?**
Both are correct. Optimistic locking holds no lock while the application
thinks, and conflicts are rare for most SKUs. Under heavy contention on one
SKU, pessimistic locking would be better, because retries waste work. The
race test (10 orders for the last unit, exactly one wins) proves ours is
correct.

**How do you know your tests test anything?**
Mutation checks: for each guarantee, I deleted the code that provides it and
watched a specific test fail. One race test was passing without being
concurrent (the connection pool grew lazily), so I fixed the pool and made
the test assert that conflicts actually happened.

**A consumer crashes but the pod stays up. What happens?**
In the first version, nothing visible: the HTTP server kept answering
healthy. Now liveness reports DOWN, so the orchestrator restarts it, and the
crash is logged at CRITICAL.

## What would change at 100× scale

- **Outbox relay:** replace polling with change data capture (Debezium reading
  the write-ahead log), or at least run several relays, which `SKIP LOCKED`
  already allows.
- **Consumers:** more partitions and more consumer instances; retry topics
  (`orders.created.retry.1m`, …) instead of blocking the consumer thread
  during backoff, so one bad order doesn't hold back the others.
- **Payments:** a reconciliation job against the provider's charge list, and a
  reservation expiry job, so a dead-lettered order releases its stock.
- **Inventory:** for very hot SKUs, split stock into buckets or move to
  pessimistic locking to cut retry waste.
- **Idempotency storage:** keys with a TTL in a replicated store, and the
  dedup tables pruned by age.
- **Contracts:** a schema registry that rejects incompatible schema changes
  at publish time instead of in tests.
