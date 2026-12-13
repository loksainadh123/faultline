# 0004. Spring Boot 4.2 instead of Spring Boot 3

- Status: Accepted
- Date: 2026-12-13

## Context

The project spec called for Spring Boot 3. When Phase 1 started (2026-12-13),
the support dates (endoflife.date) were:

| Line | Free (OSS) support until |
|---|---|
| 3.5, the last 3.x line | ended 2026-06-30 |
| 4.1 | 2027-07-31 |
| 4.2 (released 2026-11-30) | 2027-12-31 |

Starting a new project on 3.5 would mean no free security patches from day one.

## Decision

Use **Spring Boot 4.2** (Spring Framework 7, Jackson 3) for order-service and
payment-service. Everything else the spec requires supports it:

- Resilience4j 2.4.0 ships a `resilience4j-spring-boot4` module;
- Testcontainers 2.0.x is the version Spring Boot 4.2 manages;
- the JSON Schema validator has a Jackson 3 line (3.0.x).

## Consequences

- The longest support window of any option, which covers the time this project
  will be shown in interviews.
- Jackson 3 lives in new packages (`tools.jackson.*`) and its exceptions are
  unchecked. Boot 4 also split auto-configuration into modules: for example
  `spring-boot-starter-webmvc`, `spring-boot-starter-kafka` and a separate
  `spring-boot-starter-flyway`.
- 4.2.0 is a fresh release, so we may hit early bugs. If one blocks us, 4.1 is
  the fallback, with a change to the version in `pom.xml` and no code changes.
- Interview angle: choosing the framework version by checking support windows
  is a deliberate engineering decision, not a default.
