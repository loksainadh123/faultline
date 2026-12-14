# Dependency down

A dependency is unreachable: connections are refused, or the host does not
answer at all. Every operation that needs it fails, and work that can be retried
(Kafka messages) piles up instead of completing.

## Symptoms

- The service that uses the dependency logs connection errors (connection
  refused, unknown host, connection reset) on every attempt.
- If the dependency is needed to handle Kafka messages, `consumer_error_ratio`
  jumps, the `HighErrorRate` alert with signal kafka fires, and
  `ConsumerLagGrowing` follows because redelivered messages never succeed.
- If it is needed to answer HTTP requests, `http_error_ratio` rises instead.
- `up` for the service itself usually stays 1: the service is alive, its
  dependency is not.

## How to confirm

1. `search_logs` for the alerting service at level error: the same connection
   error repeated, naming the dependency (Redis, Postgres, Kafka).
2. `get_service_topology`: which node is that dependency, and which other
   services use it. If those services are healthy, the problem is the link from
   this one service, otherwise the dependency itself.
3. `get_kafka_lag` for the service's consumer group: lag that only grows.
4. `search_logs` for the dependency's own container (postgres, redis, redpanda),
   without a level filter: a container that stopped logging or restarted is a hint.

## Telling it apart from similar failures

- Dependency latency gives slow successes; this gives fast failures.
- A consumer stall also grows lag, but without errors: the consumer is not
  failing, it is not making progress.
- An external provider that fails is also a dependency, but outside our
  control; use the external_provider_degraded runbook for payment-provider-sim.

## Which node to name as the root cause

Name the dependency node (for example `redis`, `redpanda` or a `*-db` node), not
the service whose errors you saw first.

## Mitigation

Propose, for a human to approve:
- Restore the dependency (restart its container, fix the network path).
- Do not restart the consuming service: it will fail the same way, and the
  redelivered backlog drains by itself once the dependency is back.

## Escalate when

The dependency does not come back after a restart, or its data may be lost
(Postgres or Redpanda volume problems).
