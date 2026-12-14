# Consumer stall

A Kafka consumer is alive but stops making progress: it is blocked, waiting for
something that never comes, or its consumer task died while the process keeps
running. Nothing fails, so error alerts stay quiet; the backlog just grows.

## Symptoms

- `ConsumerLagGrowing` fires for one consumer group, and lag only grows.
- `consumer_throughput` of that service falls to about 0, while producers keep
  sending messages at the usual rate.
- No error increase: `consumer_error_ratio` stays low, and the logs show no flood
  of exceptions.
- The service answers health checks and `up` stays 1. For the Python services,
  `consumer_running` is 0 if the consumer task died, and stays 1 if it is blocked.

## How to confirm

1. `get_kafka_lag` for the group: growing lag, and whether the group still has a
   connected member. A connected member that does not consume is stalled.
2. `query_metrics consumer_throughput` for the service, and for a producer of the
   same topic: messages go in, none come out.
3. `query_metrics consumer_running` (Python services): 0 means the task died,
   1 means it is blocked inside message handling.
4. `search_logs` for the service: the last messages it handled, and any warning
   about waiting, or a crash of the consumer task.

## Telling it apart from similar failures

- With a dependency down, the consumer keeps trying and failing: errors rise.
  A stalled consumer does not try.
- With a poison message, the consumer rejects messages and moves on: lag stays
  low and the dead-letter topic grows.
- Slow processing (resource exhaustion) still has throughput above 0.

## Which node to name as the root cause

The stalled consuming service.

## Mitigation

Propose, for a human to approve:
- Restart the consuming service; it resumes from its last committed offset, so no
  message is lost.
- If it stalls again, roll back the change that introduced the blocking wait.

## Escalate when

The backlog will take too long to drain after the restart, or the stall returns.
