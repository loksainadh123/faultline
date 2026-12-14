# External provider degraded

A third-party service we call (payment-provider-sim, the card processor) is
failing or slow. We cannot fix it; we can only limit the damage and wait for it,
or switch providers.

## Symptoms

- payment-service's `outbound_error_ratio` toward payment-provider-sim rises:
  5xx answers, or no answer at all (timeouts).
- Or its `outbound_p99_latency` toward the provider rises to the read timeout.
- `circuit_breaker_state` switches to open when failures persist: calls are
  then refused immediately until the breaker lets a test call through.
- Payments fail or are retried; orders stay pending. Card declines are not
  errors: a declined card is a normal answer.

## How to confirm

1. `query_metrics outbound_error_ratio` and `outbound_p99_latency` for
   payment-service, per called service: failures toward the provider only, while
   calls to inventory-service are fine.
2. `query_metrics circuit_breaker_state` for payment-service: when it opened.
3. `search_logs` for payment-service at level info: failed payments name their
   reason, `PROVIDER_ERROR` for a 5xx answer and `PROVIDER_UNAVAILABLE` while the
   circuit breaker is open (`CARD_DECLINED` is the customer's card, not an
   outage). Calls that got no answer fail with an error and are retried.
4. `find_slow_spans` for payment-service with `errors_only`: the failing spans are
   calls to the provider.

## Telling it apart from similar failures

- A deploy shortly before (of any service) is not the cause if the errors are the
  provider's 5xx answers or timeouts; check what failed, not what changed.
- A misconfigured client timeout also makes provider calls time out, but then
  the provider is not slow; compare the timeout with the provider's usual latency.
- If calls to every dependency fail, payment-service itself is the problem.

## Which node to name as the root cause

`payment-provider-sim`, the external provider, not payment-service.

## Mitigation

Propose, for a human to approve:
- Nothing to restart on our side. Let the circuit breaker protect the service;
  payments resume when the provider recovers.
- Tell the provider, and consider pausing order intake if payments cannot be taken.

## Escalate when

The provider stays degraded beyond a few minutes, or orders need to be cancelled.
