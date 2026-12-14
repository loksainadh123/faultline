# 0006. Observability stack: how metrics, traces and logs are collected

- Status: Accepted
- Date: 2026-12-13

## Context

The incident agent (Phases 4–5) can only be as good as the telemetry it reads:
it needs metrics to see that something is wrong, traces to see where, and logs
to see why, all linked by one trace ID. Everything must run on the laptop's
budget (`obs` planned at ~1 GiB, `docs/RESOURCES.md`) and cost nothing.

## Decision

| Signal | Path | Store |
|---|---|---|
| Metrics | Prometheus **pulls** `/actuator/prometheus` (Java) and `/metrics` (Python) every 15 s | Prometheus, 1 day |
| Traces | services push OTLP → OpenTelemetry Collector → Tempo, **100% sampled** | Tempo, 24 h |
| Logs | services print JSON to stdout; the collector **tails Docker's json-file logs** → Loki (OTLP) | Loki, 24 h |
| Alerts | Prometheus rules → Alertmanager → webhook `http://agent:8086/alerts` | — |

Details that matter:

- **Java:** Spring Boot 4's own OpenTelemetry starter (Micrometer Observation),
  not the OpenTelemetry Java agent. **Python:** the OpenTelemetry SDK with
  FastAPI and psycopg instrumentation; Kafka spans are started by hand from the
  record's `traceparent` header. The Java outbox stores that header with each
  event, so a trace survives the relay.
- **Noise is dropped at the source:** health checks, scrapes and database
  calls outside any request (pool checks, the outbox relay's polls) create no
  traces.
- **One name everywhere:** the Compose service name is `job` in Prometheus,
  `service.name` in Tempo and `service_name` in Loki. `trace_id` is Loki
  structured metadata, not an index label, so it doesn't explode the index.
- **Grafana links the three:** exemplars on the Java services' latency
  histograms open the trace, a log line's `trace_id` opens the trace, and a
  trace opens its logs.
- **Deploy log:** `scripts/deploy.sh` writes `faultline.deploys` and a Grafana
  annotation, so incidents can be lined up with changes.

## Consequences

- A dead service is visible as `up == 0` without any extra exporter, because
  Prometheus does the asking. That is the ServiceDown alert's main signal.
- 100% sampling is affordable at 2 orders/s and makes every order findable,
  which the evals need. At real traffic this would be tail sampling.
- Logs need no code or driver change in the services, and a crashed process's
  last lines are still collected (they are in Docker's file).
- The collector runs as root with `/var/lib/docker/containers` mounted
  read-only. That is broad read access for one container; acceptable locally,
  not on a shared host.
- It starts reading existing files at the end (`start_at: end`). Once, in CI,
  the collector failed to parse one Docker log entry right after starting
  (`invalid character 'r'`), most likely a read that began mid-line; it didn't
  reproduce locally over five restarts under heavy logging. Such an entry has
  no service label, so it is dropped: at worst one lost line.
- **Loki stops ingesting when its disk is over 90% full** (WAL threshold):
  every push gets HTTP 503 and logs silently stop. This failed CI once
  (`f905295`); on the laptop it would look like "no logs" with healthy
  services.
- Bind-mounted configs are read only at startup, so `make up-obs` restarts
  the obs containers to apply an edited config.
- The `deploys` table is created by `deploy.sh` (`CREATE TABLE IF NOT EXISTS`),
  not by a migration tool. When the agent gets migrations for the `faultline`
  database, the table moves there.
- Measured cost: the six obs containers used 0.51–0.72 GiB of their 1.2 GiB
  of limits under load; tracing added about 40 MiB to each Java service
  (`docs/RESOURCES.md`, Phase 2).

## Alternatives considered

- **OpenTelemetry Java agent:** zero code, but it adds startup time and memory
  to JVMs that are already the tightest containers, and it instruments
  everything by default. The starter keeps instrumentation explicit.
- **Push metrics through the collector (OTLP):** one pipeline for all signals,
  but a silent service then looks like a quiet one, and the collector would
  sit on the alerting path.
- **Grafana Alloy or Promtail for logs:** both work. The collector is already
  running for traces, so one fewer container. **Docker's Loki logging driver:**
  a plugin installed on the Docker host, outside Compose, and a container's
  logging can stall while Loki is unreachable.
- **Apps send logs over OTLP:** a logging bridge in every service, and logs are
  lost when the export fails or the process dies.
- **Jaeger instead of Tempo:** fine for traces, but Tempo plugs into the same
  Grafana links (trace ↔ logs ↔ exemplars) as Loki and Prometheus.
- **Elasticsearch/OpenSearch for logs:** full-text indexing costs far more
  memory than Loki's label index; it doesn't fit the 5 GB Docker cap.
