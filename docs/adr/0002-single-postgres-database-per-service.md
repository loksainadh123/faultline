# 0002. One Postgres container, one database per service

- Status: Accepted
- Date: 2026-12-13

## Context

Four services own relational data (orders, payments, inventory, notifications),
and the agent needs a store for incidents plus pgvector for runbook search. The
microservice rule is that each service owns its data: no other service reads or
writes it directly. One Postgres container per service would mean five
server processes, each with its own shared buffers and its own memory limit to
budget, and the memory budget is tight.

## Decision

Run **one Postgres 17 container** (the `pgvector/pgvector` image) holding **one
database and one login role per service**: `orders`/`orders_svc`,
`payments`/`payments_svc`, `inventory`/`inventory_svc`,
`notifications`/`notifications_svc`, `faultline`/`faultline_svc`.

Isolation is enforced by the database, not by convention:

- each role owns only its own database;
- `CONNECT` and `TEMP` are revoked from `PUBLIC` on every database, so
  `orders_svc` cannot even connect to `payments`;
- every TCP connection needs a password (`scram-sha-256`), including loopback
  inside the container. Only the Unix socket used by init scripts is trusted.

The smoke test checks all three properties.

## Consequences

- One process and one set of shared buffers instead of five, which fits the
  budget (measured idle usage is about 19 MiB).
- Data ownership is still real: a service that wants another service's data
  has to go through its API or its events.
- Shared fate: if this Postgres is slow or down, every service's database is
  affected. That is acceptable for a demo, and it gives the fault scenarios a
  realistic blast radius. The Phase 3 fault scenarios will target one service's
  connection path (with Toxiproxy), so ground truth stays per service.
- `max_connections=60` is shared by all services, so each service gets a small
  pool. The "connection pool exhaustion" scenario relies on this ceiling.
- In production, each service would get its own instance (for example, its own
  RDS instance) so it can be scaled, tuned and failed over independently.
  Splitting later means changing connection strings, not code.

## Alternatives considered

- **One container per service:** the most faithful to production, but about 4×
  the memory for no benefit locally.
- **One database with a schema per service:** lighter still, but isolation
  becomes grants inside a single database, which are easier to get wrong.
  Separate databases also match the "database per service" interview
  vocabulary directly.
