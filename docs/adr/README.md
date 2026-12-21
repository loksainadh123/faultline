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
| [0007](0007-fault-injection.md) | Fault injection: Toxiproxy in chaos mode, planted bugs behind flag files, a host CLI that checks every run | Accepted |
| [0008](0008-memory-limits-are-hard-caps.md) | Memory limits are hard caps: no swap for any container | Accepted |
| [0009](0009-mcp-tool-server.md) | MCP tool server: eight read-only named tools over stateless HTTP, in their own container | Accepted |
| [0010](0010-runbook-search.md) | Runbook search: pgvector in the existing Postgres, Gemini embeddings with a hashing fallback | Accepted |
| [0011](0011-agent-loop.md) | Incident agent: a plain-Python loop with native tool calling, one investigation per incident | Accepted |
| [0012](0012-llm-providers.md) | LLM providers: one interface over the providers' REST APIs, Gemini by default | Accepted |
| [0013](0013-evidence-verification.md) | Evidence verification: cited ids must exist and quoted values must appear | Accepted |
| [0014](0014-record-replay-evals.md) | Evals: record incidents live, score agent variants in replay | Accepted |
| [0015](0015-compute-runbook-search-in-replay.md) | Replay works out runbook searches from an index snapshot | Accepted |
| [0016](0016-fix-the-loop-not-the-prompt.md) | After the baseline, fix the loop's mechanics, not the prompt | Accepted |
| [0017](0017-human-approved-remediation.md) | Remediation: code proposes, a human approves, a host executor runs it | Accepted |
| [0018](0018-no-cloud-deploy.md) | No cloud deploy: Faultline stays a local stack | Accepted |
