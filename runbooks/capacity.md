# Capacity

The system receives more work than it was sized for. Nothing is broken and
nothing changed: traffic grew, and the slowest part of the system saturates first.

## Symptoms

- `request_rate` (order-service) or `consumer_throughput` is clearly above its
  usual level before the latency rises.
- Latency rises across the request path, `db_pool_utilization` and `cpu_cores`
  are high in several services at once, and consumer lag grows.
- Errors appear only when queues and timeouts overflow.

## How to confirm

1. `query_metrics request_rate` for order-service over 60 minutes: a rise in
   traffic that precedes the latency.
2. `cpu_cores`, `db_pool_utilization` and `memory_ratio` for each service: find
   the first one to saturate; that is the bottleneck.
3. `get_recent_deploys`: no deploy or flag change at the start.
4. `find_slow_spans`: time spread across many spans and services, not one slow call.

## Telling it apart from similar failures

- Resource exhaustion happens at normal traffic, in one service.
- Dependency latency makes individual dependency calls slow at normal traffic.
- If traffic is normal, this is not a capacity problem.

## Which node to name as the root cause

The bottleneck: the first service or node to saturate under the extra load.

## Mitigation

Propose, for a human to approve:
- Shed or slow down the extra load (rate limiting at the entry point).
- Add capacity to the bottleneck (more instances, a larger pool if the database
  has room).

## Escalate when

The extra traffic is unexpected, for example a retry storm or abuse.
