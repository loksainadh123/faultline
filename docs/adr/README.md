# Architecture Decision Records

One page per significant decision: context, decision, consequences, and the
alternatives considered. An ADR is never edited to reverse it; a new ADR
supersedes it.

| # | Decision | Status |
|---|---|---|
| [0001](0001-redpanda-for-local-kafka.md) | Redpanda as the local Kafka-API broker | Accepted |
| [0002](0002-single-postgres-database-per-service.md) | One Postgres container, one database per service | Accepted |
| [0003](0003-transactional-outbox.md) | Transactional outbox for publishing events | Accepted |
| [0004](0004-spring-boot-4.md) | Spring Boot 4.2 instead of Spring Boot 3 | Accepted |
| [0005](0005-payment-failure-semantics.md) | A payment is FAILED only when nobody was charged | Accepted |
| [0006](0006-observability-stack.md) | Observability stack: pull metrics, OTLP traces, Docker logs via the collector | Accepted |
