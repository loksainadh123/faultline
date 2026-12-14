# Resource exhaustion

A service runs out of something it owns: CPU, memory, or the connections in its
own database pool. The service itself is the bottleneck; its dependencies are
healthy, and requests wait or fail inside the service.

## Symptoms

- CPU: `cpu_cores` for the service rises toward what one process can use, and
  `p99_latency` rises on every endpoint, because requests wait behind each other.
  A single event loop (the Python services) saturates at about one core.
- Memory: `memory_ratio` climbs steadily and `MemoryNearLimit` fires above 0.9.
  At 1 the container is OOM-killed: `up` drops to 0, `ServiceDown` fires, and
  callers get connection errors until it restarts.
- Connection pool: `db_pool_utilization` stays at 1 and `db_pool_pending` grows,
  even though each database query is fast.

## How to confirm

1. `query_metrics` for the service: `cpu_cores`, `memory_ratio`,
   `db_pool_utilization` and `db_pool_pending`. Find the one that is pinned.
2. For memory, look at the trend: a steady climb that does not fall back after
   garbage collection is a leak, a step up with traffic is load.
3. For the pool, `find_slow_spans`: requests that wait for a connection, then run
   fast queries, mean connections are held elsewhere, by long-running work the
   service started itself, not by slow queries.
4. `search_logs` for the service: pool timeout messages, or a restart after an
   OOM kill.

## Telling it apart from similar failures

- Dependency latency also fills the pool, but there the individual queries are
  slow. Here the queries are fast and something else holds the connections.
- Capacity problems come from more traffic than usual; check `request_rate`.
  Exhaustion happens at normal traffic.
- A container killed for memory looks like a dependency down to its callers.
  Follow the callers' connection errors back to the killed service.

## Which node to name as the root cause

The service whose resource is exhausted, even if the first alert came from a
caller that depends on it.

## Mitigation

Propose, for a human to approve:
- Find and turn off the work that consumes the resource (a feature flag, a
  background job), or roll back the deploy that introduced it.
- Restarting the service clears a leak or a stuck pool for a while only;
  combine it with the fix.
- Raising the limit (memory, pool size) hides the problem; do it only to buy time.

## Escalate when

The service keeps being OOM-killed after a restart, or the cause is not in our code.
