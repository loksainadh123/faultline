# 0005. A payment is FAILED only when we know nobody was charged

- Status: Accepted
- Date: 2026-12-13

## Context

payment-service calls an external card provider over HTTP. A call can end
three ways:

1. **A definite answer:** charged, declined, or a 5xx error. The provider
   promises that a 5xx means no charge was made, and that 5xx answers are not
   stored against the idempotency key.
2. **No answer:** a read timeout or a dropped connection. The request may
   have reached the provider and charged the card, or it may not have.
3. **Not sent:** the circuit breaker is open and refuses the call.

Marking a payment FAILED tells the order, inventory and notification services
that the customer paid nothing. Inventory then releases the stock. If the
card was in fact charged, the customer pays for an order that was cancelled.
That is the worst outcome for a shop, worse than an order that waits.

## Decision

- Mark a payment **FAILED** only when we know no charge was made: a decline,
  out of stock (no charge is attempted), a 5xx after retries, or an open
  breaker when **no earlier attempt for this order was ever sent**.
- When the outcome is **unknown** (no answer, the provider says the key is
  still in progress, or an open breaker after an earlier attempt), throw a
  `TransientException`. Kafka redelivers the event with exponential backoff
  for about 5 minutes, then sends it to `payments.dlq` for a human.
- Every retry uses the same `Idempotency-Key` (`order-<id>`), so asking again
  either returns the stored answer or makes the first and only charge.
- Record "an attempt was sent" in `charge_attempts` *before* each call. The
  open-breaker case reads it to tell case 3 apart from case 2.

## Consequences

- No customer is charged for a failed order, as long as the provider honours
  its idempotency key.
- An order can stay PENDING for minutes while the provider is unreachable.
  That shows up as consumer lag, which Phase 2 makes visible in metrics.
- Retries happen on the single consumer thread, so one stuck order delays
  every order that consumer reads, not only those in its own partition. That
  keeps each order's events in order and makes an outage visible, at the cost
  of throughput.
- **Known gap:** an event that ends in `payments.dlq` leaves its order PENDING
  and its stock reservation RESERVED, because nothing expires reservations.
  A human (or, from Phase 7, an approved remediation) has to resolve it.

## Alternatives considered

- **Treat a timeout as a failure.** Simple, but it can lose a real charge
  (the customer pays for a cancelled order).
- **Query the provider for the charge status before deciding.** That is what
  real integrations do, but it needs a lookup endpoint. Retrying with the same
  idempotency key gets the same answer with the API we already have.
- **Reconcile later with a batch job.** Correct in the end, but out of scope
  for Phase 1 and it hides the problem from the on-call view.
