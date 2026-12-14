# Dependency latency

A dependency a service relies on (its database, Redis, the Kafka broker) still
answers, but slowly. Nothing is broken outright: requests succeed, they just take
longer, and the waiting spreads to whatever holds a connection to that dependency.

## Symptoms

- `HighLatencyP99` fires for the service that talks to the slow dependency; its
  `p99_latency` rises on every endpoint that touches the dependency, not just one.
- `db_pool_utilization` climbs toward 1 and `db_pool_pending` goes above 0: each
  query holds its connection longer, so the small pool (5 connections) runs out
  and requests queue for a connection.
- Error ratios stay low at first. Errors appear only if waits exceed a timeout.
- Callers of the affected service may see higher outbound latency too.

## How to confirm

1. `query_metrics p99_latency` and `db_pool_pending` for the alerting service:
   latency and pool waits rising together point at the database.
2. `find_slow_spans` for that service: in the slowest traces, look at where the
   time goes. Database spans (`db.system` = postgresql) that are much longer
   than usual, while the service's own code spans are short, put the time in the
   dependency.
3. `get_trace` on one slow trace to check that every database call in it is slow,
   not one unusual query.
4. `get_recent_deploys` for the service: no deploy or flag change should line up
   with the start; if one does, read the bad_deploy and config_error runbooks.

## Telling it apart from similar failures

- Resource exhaustion inside the service (CPU, a pool held by the service's own
  long-running work) also raises latency and pool waits. There the service's own
  spans or `cpu_cores` explain the time; here the individual database calls are slow.
- Dependency down produces connection errors and failed requests, not slow
  successes.
- Unrelated noise (a different service logging many warnings) can start at the
  same time. A signal only counts if it explains the slow spans you found.

## Which node to name as the root cause

Name the dependency node from `get_service_topology`, for example
`order-service-db` when order-service's queries are slow, not the service that
alerted. The service is the victim; the slow node is the cause.

## Mitigation

Propose, for a human to approve:
- Find what made the dependency slow (network, load on the database host, a
  lock) and remove it.
- Until then, reduce the load on it (pause batch jobs) rather than enlarging the
  connection pool, which only queues more work against the slow dependency.

## Escalate when

The slowness is in shared infrastructure (the single Postgres container hosts
every service's database), or latency keeps rising after load is reduced.
