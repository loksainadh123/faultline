# Security

Faultline runs on one laptop. Everything binds to 127.0.0.1, and there is no
login. This page is the threat model for that setting: what is protected, how,
and what is out of scope. Decisions are in the ADRs it links.

## What we protect against

| Threat | Defense | Where |
|---|---|---|
| The model, or text it reads, triggers a harmful action | Read-only tools; actions proposed by code from a two-item allowlist, approved by a person, run by a separate process that checks again | ADRs 0009, 0017 |
| Prompt injection in logs, traces or runbooks | Tool output is data in a tool result, never instructions; suspicious text is flagged (`injection_suspected`); cited evidence is checked by code | ADR 0013, `agent/src/incident_agent/loop.py` |
| Secrets or personal data reaching the model | Every tool result is redacted before it leaves the MCP server: passwords in URLs, bearer and basic tokens, JWTs, Google and AWS keys, `key=value` secrets, emails, card numbers | `mcp-observability/src/mcp_observability/redaction.py` |
| A tool call that runs too long or returns too much | 10 s per call, 16 KiB per result (lists are cut, `truncated` is set), at most 3 calls at once, LogQL and PromQL built server-side from fixed templates | ADR 0009 |
| Another web page in the same browser approving an action | Decisions need the `X-Faultline-Console` header (a CORS preflight that is never approved); the agent and Vite check the Host header (DNS rebinding); Vite serves no file outside `console/` and `evals/reports/` | ADR 0017 |
| Anything on the network reaching the stack | All 17 published ports bind to 127.0.0.1 | `docker-compose.yml` |
| A compromised container gaining privileges | Our 7 images run as a non-root user; the containers that run our code drop every Linux capability and set `no-new-privileges` | `x-hardened` in `docker-compose.yml` |
| Secrets in the repository | `.env` is git-ignored; `.env.example` has placeholders; gitleaks scans the whole history in CI | `.github/workflows/ci.yml` |
| A vulnerable dependency | `make audit` (OSV-Scanner) fails on any known vulnerability in Python, npm or the Java services' runtime jars; runs in CI | below |
| A tampered CI action | Every GitHub Action is pinned to a commit hash; jobs get read-only repository access | `.github/workflows/ci.yml` |

## Database roles (least privilege)

One Postgres instance, one database per service (ADR 0002). Every role is
`NOSUPERUSER NOCREATEDB NOCREATEROLE`, and `CONNECT` is revoked from `PUBLIC`
on every database, so a role can only reach the database it was given.

| Role | Used by | Can |
|---|---|---|
| `orders_svc`, `payments_svc`, `inventory_svc`, `notifications_svc` | each app service | own its database; nothing else |
| `faultline_svc` | `scripts/deploy.sh` | own the `faultline` database (deploy log, runbook index) |
| `mcp_reader` | MCP server | read `deploys` and `runbook_chunks`; every transaction read-only; 5 s statement timeout |
| `runbook_indexer` | runbook indexer job | read and write `runbook_chunks` only; 30 s statement timeout |
| `agent_svc` | incident agent | own the `agent` database |
| `executor_svc` | executor (host) | read `actions` and `incidents (id, resolved_at)`; update an action's `status`, `started_at`, `finished_at`, `result`; insert into `audit_log`. Cannot approve, delete, or read incident contents or tool output |

`audit_log` refuses UPDATE and DELETE for every role, through a trigger.
`make test-remediation-live` checks both as `executor_svc`: deleting from the
audit log fails, and approving an action fails.

## Other services

- **Redis** requires a password. **Redpanda** has no authentication: it is
  reachable only inside the Compose network and on 127.0.0.1.
- **Grafana** opens dashboards to anonymous viewers (read-only, the Viewer
  role). Explore and every change need the admin password from `.env`.
- **The OTel collector runs as root.** It has to read Docker's log files, which
  root owns. The mount is read-only, and its config opens only container log
  files.
- **Third-party images** (Postgres, Redis, Redpanda, the observability stack,
  Toxiproxy, k6) keep their default capabilities. Several need them to start
  (Postgres changes file owners on first start). They are pinned to exact
  version tags.

## Dependency scanning

`make audit` runs OSV-Scanner v2.8.0 (its Docker image) twice:
1. over every `uv.lock`, `package-lock.json` and `pom.xml` in the repository;
2. over a list of each Java service's runtime jars, made by Maven.

The second run exists because OSV resolves only part of a Spring Boot pom:
17 of order-service's 113 runtime jars. Maven knows the exact list, and
`scripts/maven-sbom.py` turns it into a CycloneDX file.

The first scan (2026-12-21) found 12 known vulnerabilities in two Java
libraries that `kafka-clients` 4.4.0 brings in: lz4-java 1.11.2 (3) and
snappy-java 1.1.10.7 (3), in each of the two Java services. Both are pinned to
fixed releases (1.11.4, 1.1.10.12) in the services' `dependencyManagement`,
until Kafka itself moves past them. The Java test suites pass with them, and
`make audit` now reports no issues.

### The images

`make audit` checks what we choose: our dependencies. The images also carry
their base OS packages. These were scanned once by hand (2026-12-21): each image
was exported with `docker save` and scanned with `osv-scanner scan image
--archive`, after rebuilding on the newest base images.

| Images | Base | Findings | With a fix available |
|---|---|---|---|
| order-service, payment-service | `eclipse-temurin:21.0.13.1_2-jre` (Ubuntu 26.04) | 75 in 24 packages (1 critical, 18 high) | 23, all in Ubuntu packages and Ubuntu's `pebble` binary (Go stdlib) |
| the five Python images | `python:3.12.16-slim` (Debian 13) | 85 in 17 packages (2 critical, 24 high) | 12, all in pip 25.0.1 (installed, and the wheel `ensurepip` bundles) |

None of them is in our code or in a library our code loads. The Java jars came
out clean once lz4-java and snappy-java were pinned. Moving from Temurin
`21.0.13_9` to `21.0.13.1_2` took the Java images from 83 findings to 75.
Our Python services run from a virtualenv that uv builds, and the containers
never install packages, so pip is never run. Every other Python-image finding
had no fix in Debian at the time.

The remedy is to bump the base image when upstream publishes a fixed one. Patching
packages in our own Dockerfiles (`apt-get upgrade`) would make builds depend on the
day they ran. The scan isn't in CI: base-image findings without a fix would fail
every run.

## Out of scope (known limits)

- **Authentication.** Anyone who can open 127.0.0.1:5173 can approve an
  action. The operator name is a label, not an identity. A shared host would
  need real sign-in first (ADR 0017).
- **Encryption in transit.** Services talk in plain text inside the Compose
  network.
- **Supply chain beyond pinning.** Images and actions are pinned by version
  or commit; image signatures are not verified.
