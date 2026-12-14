# Configuration error

A setting is wrong: a timeout too short, a limit too low, a wrong address. The
code is fine and the dependencies are fine, but the service uses them with the
wrong parameters, so healthy calls fail.

## Symptoms

- One service's calls to a dependency fail, often all of them, as timeouts or
  limit errors, while the dependency itself reports normal latency and no errors.
- The failure starts at a deploy or a config change, not gradually.
- For a service that handles Kafka messages, each failed message is retried and
  redelivered, so `consumer_error_ratio` rises and lag grows.

## How to confirm

1. `get_recent_deploys` for the failing service: look for a deploy, and at its
   `changed_flags`, at the start of the incident.
2. `search_logs` for the service at level error: timeouts or limit errors with a
   value that looks wrong (a timeout of a few milliseconds, a limit of zero).
3. Compare both ends of the call: `outbound_p99_latency` and
   `outbound_error_ratio` from the caller, with `p99_latency` of the callee. A
   callee that answers quickly while the caller times out means the caller's
   setting is wrong.
4. `find_slow_spans` with `errors_only`: client spans that fail after a very short
   duration show the timeout that was actually applied.

## Telling it apart from similar failures

- In a cascading failure the callee really is slow and the caller's timeouts are
  correct. Check the callee's own latency before blaming configuration.
- In a bad deploy the new code throws exceptions; here calls fail with timeouts or
  limits.

## Which node to name as the root cause

The service whose configuration is wrong, usually the caller, not the
dependency it calls.

## Mitigation

Propose, for a human to approve:
- Restore the previous value of the setting (roll back the deploy or revert the
  flag) and verify calls succeed.
- Afterwards, add a check that rejects impossible values at startup.

## Escalate when

The correct value is unclear, or the setting is shared with other services.
