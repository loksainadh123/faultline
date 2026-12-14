# Cascading failure

One service becomes slow or fails, and the services that call it fail in turn:
their requests time out, their retries add load, and their own callers back up.
The alerts arrive from several services; only one of them is the origin.

## Symptoms

- Alerts from more than one service within minutes: high latency where the
  problem started, errors and growing lag in the services upstream of it.
- The caller's `outbound_p99_latency` to one service sits at the caller's timeout,
  and its `outbound_error_ratio` to that service rises.
- Retries and Kafka redelivery multiply the load on the slow service.

## How to confirm

1. `get_service_topology`: draw the call path between the alerting services.
   The origin is the furthest downstream service that is unhealthy by itself.
2. `query_metrics p99_latency` of that downstream service: its own latency is
   high, longer than its caller's timeout.
3. `query_metrics outbound_p99_latency` and `outbound_error_ratio` of the caller:
   failures toward that one service, while its other calls are fine.
4. `find_slow_spans` for the downstream service, then `get_trace`: the time is
   spent inside it, not in the caller.

## Telling it apart from similar failures

- With a configuration error, the callee answers quickly and the caller's timeout
  is too short. Here the callee really is slow.
- With dependency latency, the slow part is a database or Redis node, not one of
  our services.
- Resource exhaustion inside the downstream service can be the reason it is slow;
  the category is still cascading failure when the main damage is in its callers.

## Which node to name as the root cause

The downstream service where the slowness or failure starts, not the caller whose
errors are loudest.

## Mitigation

Propose, for a human to approve:
- Fix or restart the origin service.
- Protect callers: a circuit breaker or a shorter retry budget toward the slow
  service stops them from adding load.

## Escalate when

Several services stay unhealthy after the origin recovers (retry storms, backlogs
that do not drain).
