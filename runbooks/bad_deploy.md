# Bad deploy

A new version of a service is broken: a bug in new code, or a feature turned on
by the deploy, fails on real traffic. The failure starts right after the deploy
and affects only the deployed service, at first.

## Symptoms

- Errors start within minutes of a deploy of one service: `http_error_ratio` or
  `consumer_error_ratio` jumps for that service.
- The service's logs show the same exception, with a stack trace into
  application code, for most requests or messages.
- When the failing work is a Kafka message, redelivery with backoff makes lag
  grow (`ConsumerLagGrowing`) and downstream work (payments, notifications) stops.
- Dependencies look healthy: their latency and errors are unchanged.

## How to confirm

1. `get_recent_deploys`: a deploy of the failing service shortly before the
   errors began. Note its `changed_flags`: a flag turned on by the deploy is the
   likely trigger.
2. `search_logs` for that service at level error: one exception type dominating,
   and a stack trace pointing at code, not at a connection or timeout.
3. `query_metrics consumer_error_ratio` or `http_error_ratio` for the service:
   the step up should begin at the deploy time (`minutes_ago`).
4. Check the dependencies the topology lists for the service are fine, so the
   errors are not caused by something else that happened at the same time.

## Telling it apart from similar failures

- A deploy shortly before an incident is a suspect, not proof. If the deployed
  service is healthy, or its errors are connection or timeout errors caused by a
  dependency, the deploy is a coincidence; follow the evidence instead.
- A configuration error also arrives with a deploy, but its symptoms are
  timeouts or limits being hit, not exceptions in new code; see config_error.
- Poison messages also cause message-handling exceptions, but the deploy that
  matters is the producer's, and the consumer rejects the messages as invalid.

## Which node to name as the root cause

The deployed service whose new version fails.

## Mitigation

Propose, for a human to approve:
- Roll the service back to the previous version, or turn off the feature flag the
  deploy turned on.
- Messages that failed are redelivered by Kafka and succeed after the rollback;
  check the dead-letter topic for any that gave up meanwhile.

## Escalate when

A rollback is not possible (a database migration ran), or the previous version
fails too.
