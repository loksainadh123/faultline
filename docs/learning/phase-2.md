# Phase 2: Observability, learning notes

## What we built

Every service now produces metrics, traces and logs that share one trace ID,
six alert rules page a webhook where the agent will listen, and every deploy
is recorded. The `obs` profile adds six containers (ADR 0006).

```mermaid
flowchart LR
  subgraph apps[order, payment, inventory, notification]
    m[/metrics/]
    t[spans]
    l[JSON logs on stdout]
  end
  prom[Prometheus] -->|pull every 15 s| m
  t -->|OTLP| col[OTel Collector] --> tempo[Tempo]
  l --> docker[(Docker json-file)] -->|tail| col --> loki[Loki]
  prom -->|rules| am[Alertmanager] -->|webhook| agent[agent:8086/alerts]
  grafana[Grafana] --> prom & tempo & loki
  deploy[scripts/deploy.sh] --> db[(faultline.deploys)]
  deploy -->|annotation| grafana
```

| Piece | Where | What it shows |
|---|---|---|
| Java instrumentation | `ObservabilityConfig.java` (order, payment) | Spring Boot 4 OTel starter, noise filtered with `ObservationPredicate`s |
| Python instrumentation | `telemetry.py`, `metrics.py` (inventory, notification) | OTel SDK, a custom sampler, Kafka spans from `traceparent`, working-set memory |
| Collector | `infra/otel-collector/config.yaml` | traces to Tempo; Docker logs parsed, recombined and sent to Loki |
| Alerts | `infra/prometheus/rules/alerts.yml` + `tests/` | 6 alerts, unit-tested with promtool |
| Alert delivery | `infra/alertmanager/alertmanager.yml`, `scripts/test-alerts.sh` | stop a service, see the page arrive, see it resolve |
| Deploy log | `scripts/deploy.sh`, `infra/postgres/deploys.sql` | a row per deploy + a marker on every dashboard |
| Dashboards | `infra/grafana/dashboards/*.json` | Services (RED), Messaging, Resources |

## Key concepts

**Three signals, one ID.** A metric says *that* something is wrong (error
ratio up), a trace says *where* (which hop is slow), a log says *why* (the
exception). They are only useful together if you can jump between them, so
every log line carries `trace_id`, latency histograms carry exemplars (a
sample trace ID per bucket, Java services), and Grafana turns both into
links. The test `make test-obs` follows one order through all three.

**Context propagation across Kafka.** HTTP carries the W3C `traceparent`
header automatically. Kafka doesn't, and the outbox makes it harder: the
event is published later, by a relay, on another thread. So the outbox row
stores the `traceparent` of the request that created it, the relay puts it
in the Kafka header, and consumers continue that trace. Spring Kafka does
this itself; the Python consumers extract the header by hand in
`consumer_span`, a few lines instead of another instrumentation package.

**Pull vs push metrics.** Prometheus asks each service for its metrics. If a
service hangs or dies, the scrape fails and `up == 0`, which is exactly the
ServiceDown alert. With push, a dead service just goes quiet, and "quiet"
looks the same as "no traffic".

**Histograms and p99.** A p99 can't be averaged across instances, so services
export bucket counters and Prometheus computes
`histogram_quantile(0.99, sum by (job, le) (rate(..._bucket[5m])))`. The
answer is only as precise as the buckets, so the Java services use fixed
buckets around the 300 ms SLO instead of ~70 defaults per series.

**Sampling and noise.** Everything is sampled (100%), but health checks,
scrapes and background database polls make no traces at all: about 20 junk
traces a minute otherwise. In Python the sampler drops *root CLIENT spans*.
It can't filter on `db.statement`, because the psycopg instrumentation sets
attributes after the sampler has already decided.

**Cardinality.** Every distinct label combination is a separate series in
Prometheus and a separate stream in Loki. `trace_id` is unique per request,
so it is Loki *structured metadata*, not a label. Labels are low-cardinality
names: `job`, `service_name`, `status`, `uri` templates (not raw paths).

**Working set, not `memory.current`.** The kernel counts reclaimable page
cache in `memory.current`, so a healthy JVM read 97% of its limit. The
working set subtracts inactive file cache; it is what `docker stats` and
Kubernetes use, and what MemoryNearLimit alerts on.

**Alert design.** Each rule has a `for:` so a single bad scrape doesn't page;
error alerts use a ratio over 5 minutes, not a count, so they work at any
traffic level; ConsumerLagGrowing needs lag that is both large *and* still
growing, so a burst that is being worked off doesn't page. promtool unit
tests feed synthetic series and assert exact labels and annotations, for both
firing and non-firing cases. A threshold changed from 5% to 4% fails them.

**Testing the delivery path, not just the rule.** A rule that fires but never
reaches anyone is useless. `make test-alerts` stops inventory-service, waits
for ServiceDown at a stand-in receiver named `agent`, restarts it and waits for
the resolved message. Pointing Alertmanager at a wrong port makes it fail.

**Deploys as data.** "What changed?" is the first on-call question. A deploy
writes a row (service, version, commit, `changed_flags` for Phase 3) only once
the new container is healthy, and a Grafana annotation at the same timestamp.

## Trade-offs we made

| Decision | Gave up | Got |
|---|---|---|
| OTel starter, not the Java agent | automatic instrumentation of every library | explicit spans, less JVM memory and startup time |
| Pull metrics | one OTLP pipeline for everything | a dead service is `up == 0`; the collector is off the alerting path |
| Tail Docker log files | per-container isolation (collector reads all logs, as root, read-only) | no code change, crash logs survive, no Docker plugin |
| 100% trace sampling | storage at real traffic | every order is findable, which the evals need |
| 24 h retention everywhere | history | fits the laptop; incidents are investigated live |
| `deploys` table created by the script | a real migration | no migration tool for one table until the agent owns the database |

## Measured in this phase

From `docs/RESOURCES.md`, laptop only (Apple Silicon, 8 GB). Small-load
sanity numbers, not benchmarks.

- k6 at 2 orders/s for 3 minutes with the obs stack running, four runs:
  361 requests each, 0 failed, p95 for `POST /orders` between 18.0 and
  26.2 ms. `make test-e2e` after each run found no stuck order.
- Alert delivery: ServiceDown reached the webhook 50 s after inventory-service
  stopped (67 s in CI); the resolved message 28 s after it restarted (30 s in
  CI). Firing waits for a failed scrape (up to 15 s), the rule's `for: 30s`
  counted in 15 s evaluations, and Alertmanager's `group_wait` (10 s);
  resolved waits for a good scrape, an evaluation and the next
  `group_interval` flush (30 s).
- Memory: `core` + `obs` used 1.5–1.7 GiB against 3.42 GiB of limits for the
  long-running containers; the six obs containers used 0.51–0.72 GiB. Tracing
  added about 40 MiB to each Java service. Grafana needed its limit raised
  from 256m to 320m (see `docs/RESOURCES.md`).
- Prometheus held 3,769 series, two thirds of them from Redpanda.

## Likely interview questions

**How would you find why one order was slow?**
Open its trace (from the order's log line or an exemplar on the latency
panel), find the longest span, then open that service's logs for the same
trace ID. In our stack that's three clicks, and `make test-obs` checks each
link works.

**Why does a Kafka consumer's span belong to the HTTP request's trace?**
Because the `traceparent` travels in the event: stored in the outbox row with
the business change, copied into the Kafka header by the relay, and extracted
by the consumer. Without that, every consumer would start a new trace and the
order would be split in pieces.

**Your alert fires at 5% errors. Why a ratio, and why for 2 minutes?**
A count depends on traffic: 10 errors is a disaster at 20 requests and noise
at 20,000. The `for:` means one bad evaluation doesn't page; it costs two
minutes of detection time, which is fine for a warning-level problem.

**How do you test an alert?**
Two levels. promtool unit tests check the expression and the message against
synthetic data, in CI, in seconds. A live test (`make test-alerts`) breaks a
real service and checks the page reaches the webhook and resolves.

**What did your observability stack get wrong at first?**
Several things a test caught: Java traced its own health checks; Docker split
long log lines; a memory gauge counted page cache; Prometheus didn't reload an
edited config; Grafana lived at its memory limit (two plausible fixes,
`GOMEMLIMIT` and disabling unused plugins, changed nothing when measured, so
the limit went up instead); and in CI, Loki silently stopped accepting logs
when the runner's disk passed 90%.

**Why not just use a managed service (Datadog, Grafana Cloud)?**
Cost ($0 constraint) and control: the agent and the evals need the raw
telemetry and need to run offline and repeatably.

## What would change at 100× scale

- **Tail sampling** in the collector: keep every error and slow trace, a
  small share of the rest.
- **Prometheus:** remote write to a long-term store (Mimir, Thanos) and
  recording rules for the dashboard and alert expressions.
- **Loki and Tempo** in microservices mode on object storage, with retention
  measured in weeks.
- **Logs** collected by a node agent (DaemonSet), not a root container with the
  host's log directory mounted.
- **Alerts:** SLO burn-rate alerts (fast and slow windows) instead of fixed
  thresholds, and routing by team and severity.
- **Deploys** recorded by the CD pipeline, not a script.
