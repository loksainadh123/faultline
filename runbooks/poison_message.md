# Poison message

Some Kafka messages cannot be processed by a consumer, however often they are
retried: the payload is malformed, has an unsupported schema version, or
violates a rule. The consumer must not get stuck on them, so after retries they
are sent to a dead-letter topic.

## Symptoms

- `DLQGrowth` fires: messages arrive in `payments.dlq` (`dlq_rate` above 0).
- `consumer_error_ratio` of the consuming service rises; the `HighErrorRate` alert
  with signal kafka may fire.
- Consumer lag stays low, because poison messages are dead-lettered and the
  consumer moves on; healthy messages are still processed.
- The consumer's logs show validation or deserialization errors, not timeouts or
  connection errors.

## How to confirm

1. `query_metrics dlq_rate` for payment-service: how many messages per minute go
   to the dead-letter topic, and since when.
2. `search_logs` for the consumer at level error: the rejection reason. It names
   what is wrong with the message (schema version, missing field, invalid value).
3. `get_service_topology`: which service produces the topic the consumer reads.
   The rejected messages come from that producer.
4. `get_recent_deploys` for the producer: a change to what it sends often lines
   up with the start.

## Telling it apart from similar failures

- In a bad deploy the consumer's own new code fails on valid messages. Here the
  messages are invalid, and the consumer is right to reject them.
- A dependency that is down also makes message handling fail, but those messages
  succeed once it is back; poison messages never do.

## Which node to name as the root cause

The producer of the bad messages, not the consumer that dead-letters them.

## Mitigation

Propose, for a human to approve:
- Stop the producer from sending invalid messages: roll back its deploy or turn
  off the change.
- Keep the dead-lettered messages: once fixed, they can be inspected and replayed.
  Never delete them.

## Escalate when

Orders in the dead-letter topic need a business decision (refund, cancel), or
the producer cannot be rolled back.
