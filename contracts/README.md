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
| `payments.dlq` | an `orders.created` message payment-service could not process: unreadable, or still failing after ~5 min of retries. Original key and value; headers say why. | payment-service | humans and the agent |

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

## HTTP calls between services

Kafka carries facts; two calls need an answer right away and use HTTP.

**payment-service → inventory-service: `POST /reservations`** (payment-service
tests use WireMock; inventory-service tests the real endpoint)

```json
{"order_id": "<uuid>", "items": [{"sku": "SKU-0001", "quantity": 2}]}
```

| Answer | Meaning for payment-service |
|---|---|
| `201` or `200` | Reserved (`200`: this order was already reserved; the call is idempotent per `order_id`) |
| `409` | Out of stock (`out_of_stock`), or the order's reservation was already released (`reservation_released`): payment fails with `OUT_OF_STOCK`, no charge |
| `422` | Invalid request or unknown SKU |
| `5xx`, `429`, timeout | Transient: the event is redelivered with backoff (`503` also when stock rows kept changing under optimistic locking) |
| other `4xx` | Our request is wrong: dead-lettered |

**payment-service → payment provider: `POST /charges`** with an
`Idempotency-Key: order-<order_id>` header, body
`{"order_id", "amount_cents", "currency"}`. `200` charged, `402` declined,
`409` an earlier request with the same key is still running, `5xx` not charged.
See `services/payment-provider-sim`.
