# 0001. Redpanda as the local Kafka-API broker

- Status: Accepted
- Date: 2026-12-13

## Context

The demo shop is event-driven: services communicate through Kafka topics
(`orders.created`, `payments.*`, `payments.dlq`). The whole stack must run on an
8 GB laptop with Docker capped at 5 GB, and the broker shares that budget with
Postgres, Redis, two JVM services, three Python services and the observability
stack.

Apache Kafka runs on the JVM, and its start script defaults to a fixed 1 GB heap
(`-Xmx1G -Xms1G`), before page cache and JVM overhead. The services should still use standard
Kafka client libraries, so the code is portable to real Kafka or a managed
offering.

## Decision

Use **Redpanda** (single node, `--mode dev-container --smp 1 --memory 512M`) as
the local broker. It implements the Kafka wire protocol, so services use the
standard Kafka clients (Spring Kafka, a Python Kafka client) and only the
bootstrap address is configured.

Topics are created explicitly by `infra/redpanda/create-topics.sh`, and topic
auto-creation is turned off.

## Consequences

- Measured idle memory is about 100 MiB (see `docs/RESOURCES.md`), against a
  768 MiB container limit.
- Moving to Apache Kafka or a managed Kafka service is a configuration change:
  bootstrap servers plus, in production, TLS/SASL settings. No code changes.
- Dev mode disables fsync, so a crash can lose recently acknowledged
  messages. That is acceptable locally and unacceptable in production, where
  you would run 3+ brokers with replication factor 3 and `acks=all`.
- Redpanda-specific tooling (`rpk`) appears only in infra scripts and smoke
  tests, never in service code.
- Turning off auto-creation means a typo in a topic name fails loudly instead
  of quietly creating a topic nobody consumes.

## Alternatives considered

- **Apache Kafka (KRaft, single broker):** the reference implementation, but
  heavier on memory, which this laptop can't afford next to everything else.
- **Amazon SQS/SNS (or LocalStack):** a different model, with no ordered
  partitions, consumer groups or replay from an offset. Event replay and
  consumer-lag alerts are central to the fault scenarios, so a log-based broker
  fits better. A separate ADR covers Kafka vs SQS in depth.
