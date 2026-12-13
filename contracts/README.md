# Event contracts

Every Kafka event in Faultline is described by a JSON Schema in `schemas/`. Each
schema has a valid example in `examples/`. Producers test that the events they
actually serialize match the schema; consumers test that they can parse the
examples. When both sides pass, the two services agree on the format without
ever being deployed together.

| Topic | Event | Producer | Consumers |
|---|---|---|---|
| `orders.created` | `OrderCreated` v1 | order-service | payment-service |
| `payments.succeeded` | `PaymentSucceeded` v1 | payment-service | order-service, inventory-service, notification-service |
| `payments.failed` | `PaymentFailed` v1 | payment-service | order-service, inventory-service, notification-service |
| `payments.dlq` | the original bytes of an unreadable `orders.created` message | payment-service | humans and the agent |

## Envelope

Every event has the same top-level fields; the event-specific data sits in
`payload`.

| Field | Type | Meaning |
|---|---|---|
| `event_id` | UUID | Unique per event. Consumers deduplicate on it, because delivery is at-least-once. |
| `event_type` | string | `OrderCreated`, `PaymentSucceeded`, `PaymentFailed` |
| `occurred_at` | RFC 3339 timestamp, UTC | When the business fact happened, not when it was published |
| `trace_id` | 32 lowercase hex chars | W3C trace ID that ties logs, events and (from Phase 2) traces together |
| `schema_version` | integer | Version of this event's schema |
| `payload` | object | Event-specific data |

## Rules

- **Message key is `order_id`** on every topic. Kafka keeps ordering only
  within a partition, so keying by order keeps one order's events in order.
- **Money is integer cents** (`amount_cents`) plus an ISO 4217 `currency`.
  Floating point can't represent most decimal amounts exactly.
- **Schemas are strict** (`additionalProperties: false`), so a producer typo
  fails its contract test instead of shipping. Consumers, on the other hand,
  ignore fields they don't know.
- **Any change is a new version:** add `<event>.v2.schema.json`, have producers
  bump `schema_version`, and keep consumers accepting both versions until every
  producer has moved.
