# 0003. Transactional outbox for publishing events

- Status: Accepted
- Date: 2026-12-13

## Context

When order-service accepts an order it must do two things: store the order in
Postgres and publish `OrderCreated` to Kafka. These are two different systems,
and there is no transaction that spans both. Doing them one after the other
leaves a gap:

- **Write to the database, then publish:** if the process crashes or Kafka is
  down between the two, the order exists but nobody hears about it. It stays
  PENDING forever and the customer is never charged.
- **Publish, then write:** if the database write fails, payment-service charges
  for an order that doesn't exist.

This is the *dual-write problem*. payment-service has the same problem when it
stores a payment and publishes the result.

## Decision

Use the **transactional outbox** pattern in both Java services:

1. In the same database transaction as the business change, insert the
   serialized event into an `outbox` table. Both rows commit, or neither does.
2. A relay (`OutboxRelay`) polls for rows where `published_at IS NULL`, sends
   each one to Kafka, waits for the broker's acknowledgement (`acks=all`,
   idempotent producer), then sets `published_at`.
3. The relay locks rows with `SELECT … FOR UPDATE SKIP LOCKED`, so several
   instances can run without publishing the same row at the same time.
4. Published rows are deleted after 24 hours.

## Consequences

- An event is published **if and only if** the business change committed.
  `OutboxTransactionTest` proves the rollback half by making the outbox insert
  fail.
- Delivery is **at-least-once**. If the relay crashes after Kafka acknowledged
  a message but before `published_at` was committed, the message is sent again.
  Every consumer must be idempotent. Ours deduplicate on `event_id` or use
  conditional updates such as `WHERE status = 'PENDING'`.
- If Kafka is down, writes still succeed; events wait in the outbox and go out
  when it recovers (`OutboxRelayTest`). The backlog is a useful signal for the
  observability phase.
- Latency: events leave up to one poll interval (500 ms) after the commit.
- The relay holds row locks while it waits for Kafka, at most one send timeout
  (5 s) per row. That's acceptable at this scale. A busier system would send
  the batch asynchronously and mark the rows afterwards.
- Ordering: rows are published in `id` order and stop at the first failure, so
  a single relay preserves commit order. With several relays and `SKIP LOCKED`,
  order across rows isn't guaranteed. That's fine here, because each order has
  exactly one event per service.

## Alternatives considered

- **Change data capture** (for example, Debezium reading the Postgres WAL): no
  polling and lower latency, but it needs Kafka Connect and another container,
  which is far too heavy for this memory budget. It's the natural next step at
  scale.
- **Publish after commit, with retries in memory:** loses events when the
  process dies, which is exactly the case that matters.
- **Distributed transactions (XA / two-phase commit):** Kafka doesn't take part
  in XA, and 2PC couples the availability of both systems.
- **Kafka transactions:** they make consume-transform-produce within Kafka
  atomic, but they don't include the Postgres write.
