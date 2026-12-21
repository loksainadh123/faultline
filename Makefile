# Faultline developer entry points. A target is added in the phase that makes it
# work, so every target listed here does something real. `make` lists them.

SHELL := /bin/bash
.DEFAULT_GOAL := help

COMPOSE := docker compose
CORE := $(COMPOSE) --profile core
OBS := $(COMPOSE) --profile core --profile obs
# Chaos mode: docker-compose.chaos.yml adds Toxiproxy and routes three dependency
# connections through it.
CHAOS_FILES := -f docker-compose.yml -f docker-compose.chaos.yml
CHAOS := $(COMPOSE) $(CHAOS_FILES) --profile core --profile obs --profile chaos
AGENT := $(OBS) --profile agent
# "*" enables every profile, and the chaos file is included, so down/logs also reach
# Toxiproxy and services from later phases.
ALL := $(COMPOSE) $(CHAOS_FILES) --profile '*'
# Feature flag files (docker-compose.yml, x-flags-volume). Created here, by the user:
# a bind-mount source Docker has to create itself is owned by root on Linux.
FLAGS_DIR := .chaos/flags
SHELL_SCRIPTS := $(wildcard scripts/*.sh infra/*/*.sh infra/*/*/*.sh)
JAVA_SERVICES := order-service payment-service
PYTHON_SERVICES := payment-provider-sim inventory-service notification-service
# Every uv project: the Python services, the fault injector's CLI, the MCP tool server,
# the incident agent and the evaluation harness.
PYTHON_PROJECTS := $(addprefix services/,$(PYTHON_SERVICES)) chaos mcp-observability agent evals

# Maven runs on the host: cap its heap so a build doesn't squeeze an 8 GB laptop.
# Testcontainers reuse keeps test databases/brokers running between test runs.
MVN_ENV := MAVEN_OPTS="-Xmx512m" TESTCONTAINERS_REUSE_ENABLE=true

# Dependency scanning (make audit, docs/SECURITY.md).
OSV := docker run --rm -v "$(CURDIR)":/src:ro ghcr.io/google/osv-scanner:v2.8.0

.PHONY: help env-check up up-core up-obs up-chaos up-agent up-eval index-runbooks load down logs mem test test-infra test-order test-payment test-provider-sim test-inventory test-notification test-e2e test-obs test-rules test-alerts test-deploy test-chaos-wiring test-chaos-cli test-mcp test-mcp-live test-agent test-agent-live executor test-remediation-live console test-console test-evals eval-live eval eval-replay eval-index-runbooks eval-smoke eval-report chaos test-chaos deploy audit fmt lint

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-18s %s\n", $$1, $$2}'

env-check:
	@test -f .env || { echo "No .env file. Run: cp .env.example .env (then edit it)"; exit 1; }

$(FLAGS_DIR):
	mkdir -p $@

# redpanda-init is a one-shot job. `up --wait` treats any container that exits
# as a failure (even with code 0), so run the job on its own first; `run` also
# starts Redpanda and waits for it. Then (re)build and start the long-running
# services; unchanged images rebuild from cache in seconds. load-generator is
# also one-shot and only runs on `make load`.
up-core: env-check | $(FLAGS_DIR) ## Create topics, build and start the core stack, wait until healthy
	$(CORE) run --rm redpanda-init
	$(CORE) up -d --wait --build --scale redpanda-init=0 --scale load-generator=0

# The core stack plus observability. Services export traces only here; a later
# `make up-core` recreates them with export off (obs containers keep running
# until `make down`).
OBS_SERVICES := otel-collector prometheus alertmanager loki tempo grafana
up-obs: env-check | $(FLAGS_DIR) ## Core stack plus collector, Prometheus, Alertmanager, Loki, Tempo and Grafana (http://localhost:3000)
	$(CORE) run --rm redpanda-init
	TRACES_EXPORT_ENABLED=true $(OBS) up -d --wait --build --scale redpanda-init=0 --scale load-generator=0
	@# Their configs (infra/) are bind-mounted and read only at startup, and Compose
	@# doesn't restart a container whose mounted file changed: restart them, then
	@# wait until healthy again, so an edited config always takes effect.
	$(OBS) restart $(OBS_SERVICES)
	TRACES_EXPORT_ENABLED=true $(OBS) up -d --wait --scale redpanda-init=0 --scale load-generator=0

# The obs stack plus Toxiproxy in the path of three dependency connections, for the
# fault injector. A later `make up-obs` or `make up-core` routes them directly again.
up-chaos: env-check | $(FLAGS_DIR) ## Obs stack plus Toxiproxy between services and their dependencies (fault injection)
	$(CORE) run --rm redpanda-init
	TRACES_EXPORT_ENABLED=true $(CHAOS) up -d --wait --build --scale redpanda-init=0 --scale load-generator=0
	$(CHAOS) restart $(OBS_SERVICES)
	TRACES_EXPORT_ENABLED=true $(CHAOS) up -d --wait --scale redpanda-init=0 --scale load-generator=0
	@# Toxiproxy is not restarted: it could come back with a new IP, and payment-service's
	@# Redis client keeps reconnecting to the old one (measured: still refused after
	@# minutes). Its API reloads the proxies instead, so an edited toxiproxy.json takes
	@# effect, and every chaos session starts with all proxies enabled and no toxics.
	curl -fsS -o /dev/null -X POST --data-binary @infra/toxiproxy/toxiproxy.json http://127.0.0.1:8474/populate

# The obs stack plus the MCP tool server. --no-deps: the obs stack is already up, and
# without it Compose would recreate the services with trace export off.
up-agent: up-obs ## Obs stack plus the MCP tool server and the incident agent (http://localhost:8086/incidents)
	./scripts/setup-agent-db.sh
	$(AGENT) up -d --wait --build --no-deps mcp-observability
	$(MAKE) index-runbooks
	$(AGENT) up -d --wait --build --no-deps agent

# The quickstart's name for the full demo stack (README, docs/DEMO.md).
up: up-agent ## Everything the demo needs: core, obs, the MCP server and the agent (same as up-agent)

# The stack for live evals: chaos mode plus the MCP tool server, without the agent
# container. The harness runs the agent itself, on the host; an agent container would
# investigate the same alerts and spend the same model quota (and 128 MiB). Limits come
# to 3,408 MiB, and 3,472 MiB while k6 runs (docs/RESOURCES.md).
up-eval: up-chaos ## Chaos stack plus the MCP tool server, for live evals (no agent container)
	./scripts/setup-agent-db.sh
	$(CHAOS) --profile agent up -d --wait --build --no-deps mcp-observability
	$(MAKE) index-runbooks
	$(CHAOS) --profile agent stop agent

# A one-shot job, so `run` rather than `up` (see redpanda-init above). Unchanged
# runbook sections are not embedded again, so re-running it costs little.
index-runbooks: env-check ## Embed runbooks/*.md for search_runbooks; re-run after editing a runbook (needs `make up-agent`)
	$(AGENT) run --rm --build --no-deps runbook-indexer

# Load against the running stack; override with e.g. `make load RATE=5 DURATION=3m`.
RATE ?= 2
DURATION ?= 1m
load: env-check ## Send RATE orders/s for DURATION with k6 (stack must be up)
	$(CORE) run --rm --no-deps -e RATE=$(RATE) -e DURATION=$(DURATION) load-generator

down: ## Stop all Faultline containers (data volumes are kept)
	$(ALL) down

logs: ## Follow logs; filter with SERVICE=<name>
	$(ALL) logs -f --tail=100 $(SERVICE)

mem: ## Show memory and CPU per Faultline container, once
	@ids=$$(docker ps -q --filter label=com.docker.compose.project=faultline); \
	if [ -z "$$ids" ]; then echo "No Faultline containers running"; else \
	docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.CPUPerc}}' $$ids; fi

# Service suites run one after another, never in parallel: each starts its own
# Testcontainers, and running them together would not fit in memory.
test: test-order test-payment test-provider-sim test-inventory test-notification test-chaos-cli test-mcp test-agent test-evals test-console test-rules ## Run every service suite, the chaos CLI's, the MCP server's, the agent's, the eval harness's, the console's and the alert rule tests, one after another (no stack needed)

test-order: ## order-service: unit, integration and contract tests
	cd services/order-service && $(MVN_ENV) ./mvnw -B verify

test-payment: ## payment-service: unit, integration and contract tests
	cd services/payment-service && $(MVN_ENV) ./mvnw -B verify

test-provider-sim: ## payment-provider-sim: pytest
	cd services/payment-provider-sim && uv run --locked pytest

test-inventory: ## inventory-service: pytest with Testcontainers
	cd services/inventory-service && uv run --locked pytest

test-notification: ## notification-service: pytest with Testcontainers
	cd services/notification-service && uv run --locked pytest

test-chaos-cli: ## Fault injector CLI: scenario schema, actions, run loop (no stack needed)
	cd chaos && uv run --locked pytest

# Coverage is required (>= 80% of lines) for the MCP server, the agent and the eval harness.
test-mcp: ## MCP tool server: unit and protocol tests with coverage (no stack needed)
	cd mcp-observability && uv run --locked pytest --cov --cov-report=term-missing --cov-fail-under=80

test-agent: ## Incident agent: unit, store and API tests with coverage, every model faked (no stack needed)
	cd agent && uv run --locked pytest --cov --cov-report=term-missing --cov-fail-under=80

test-evals: ## Eval harness: replay, scoring and report tests with coverage, every model faked (no stack needed)
	cd evals && uv run --locked pytest --cov --cov-report=term-missing --cov-fail-under=80

test-mcp-live: env-check ## Call every MCP tool over HTTP against the live stack (run `make up-agent` first)
	./scripts/smoke-mcp.sh

test-agent-live: env-check ## Send the agent a synthetic alert and check the stored investigation (run `make up-agent` first)
	./scripts/smoke-agent.sh

# The remediation executor (ADR 0017) runs on the host, never in a container: it is the
# only process that changes the stack for the agent, and only for approved actions. It
# connects to Postgres on 127.0.0.1:5432 as executor_svc. Ctrl-C stops it.
executor: env-check | $(FLAGS_DIR) ## Run the actions a human approved in the console (run `make up-agent` first)
	set -a && . ./.env && set +a && cd agent && \
	FLAGS_DIR=$(abspath $(FLAGS_DIR)) REPO_ROOT=$(CURDIR) uv run --locked python -m incident_agent.executor

test-remediation-live: env-check ## Propose, approve and execute a flag change end to end; needs LLM_PROVIDER=fake (run `make up-agent` first)
	./scripts/smoke-remediation.sh

# The incident console (React, Vite) runs on the host like the executor. npm ci runs
# again only when the lockfile is newer than the last install.
CONSOLE_DEPS := console/node_modules/.package-lock.json

$(CONSOLE_DEPS): console/package-lock.json
	cd console && npm ci

console: $(CONSOLE_DEPS) ## Incident console on http://127.0.0.1:5173, proxying to the agent (run `make up-agent` first)
	cd console && npm run dev

test-console: $(CONSOLE_DEPS) ## Console: Vitest component tests, the API faked (no stack needed)
	cd console && npm test

test-infra: env-check ## Smoke-test the running core stack (run `make up-core` first)
	./scripts/smoke-core.sh

test-e2e: env-check ## Follow one order through every service, check nothing is stuck (stack must be up)
	./scripts/smoke-e2e.sh

test-obs: env-check ## Follow one order through traces, logs and metrics; run every dashboard query (run `make up-obs` first)
	./scripts/smoke-obs.sh

# promtool from the Prometheus image, so its version matches the server's.
PROMTOOL := docker run --rm --entrypoint promtool -v "$(CURDIR)/infra/prometheus:/etc/prometheus:ro" -w /etc/prometheus prom/prometheus:v3.17.0
test-rules: ## Check the Prometheus config, run the alert rules' and the chaos signals' promtool tests (no stack needed)
	$(PROMTOOL) check config prometheus.yml
	$(PROMTOOL) test rules tests/alerts.test.yml tests/chaos-signals.test.yml

test-alerts: env-check ## Stop inventory-service, wait for ServiceDown at the agent's webhook, restart, wait for resolved (run `make up-obs` first)
	./scripts/test-alerts.sh

test-deploy: env-check ## Deploy notification-service, check the deploy log row and Grafana marker (run `make up-obs` first)
	./scripts/test-deploy.sh

test-chaos-wiring: env-check ## Check every Toxiproxy route and runtime flag reload are live (run `make up-chaos` first)
	./scripts/smoke-chaos.sh

# One fault scenario at a time, with automatic revert (chaos/scenarios/*.yaml). Without
# SCENARIO it lists them with their ground truth.
chaos: env-check ## Run one fault scenario: make chaos SCENARIO=<id>; without SCENARIO, list them (run make up-chaos first)
	cd chaos && uv run --locked chaos $(if $(SCENARIO),run $(SCENARIO),list)

# Every scenario by default, one after another: about an hour, because each waits for a clean
# baseline and a full recovery. Each must see its expected signals and recover.
SCENARIOS ?= $(sort $(basename $(notdir $(wildcard chaos/scenarios/*.yaml))))
test-chaos: env-check ## Run fault scenarios one after another, each must pass; choose with SCENARIOS="a b" (run make up-chaos first)
	@failed=""; for s in $(SCENARIOS); do \
		(cd chaos && uv run --locked chaos run $$s) || failed="$$failed $$s"; \
	done; \
	if [ -n "$$failed" ]; then echo "failed:$$failed"; exit 1; fi; echo "all scenarios passed"

# Evals (evals/, ADR 0014). Live: one scenario at a time with automatic revert, each run
# recorded as a fixture; e.g. `make eval-live SCENARIOS="redis-down" RUNS=2`, and
# APPEND=<report> adds to an earlier live report. Replay needs no stack.
RUNS ?= 1
VARIANTS ?= V0,V1,V2,V3
eval-live: env-check ## Inject SCENARIOS RUNS times each, investigate live, record fixtures (run make up-eval first)
	set -a && . ./.env && set +a && cd evals && uv run --locked evals live $(SCENARIOS) --runs $(RUNS) $(if $(APPEND),--append $(abspath $(APPEND)))

eval-replay: env-check ## Score VARIANTS on every recorded incident (no stack needed); RESUME=<report> continues one
	set -a && . ./.env && set +a && cd evals && uv run --locked evals replay --variants $(VARIANTS) $(if $(RESUME),--resume $(abspath $(RESUME)))

# The quickstart's name for scoring: replay needs no stack, so it is the cheap one.
eval: eval-replay ## Score the agent variants on every recorded incident (same as eval-replay)

# Snapshot of the runbook index that replay ranks runbook searches with (ADR 0015); also
# checks it reproduces every runbook search the fixtures recorded live. Needs the key.
eval-index-runbooks: env-check ## Snapshot the runbook index for replay and check it against recorded searches (no stack)
	set -a && . ./.env && set +a && cd evals && uv run --locked evals index-runbooks

# Proves every committed fixture still loads, replays and renders after a code change;
# the fake model's answers are scripted, so its scores mean nothing.
eval-smoke: ## Replay every fixture with the scripted fake model and render a report (no stack, no key)
	@tmp=$$(mktemp -d) && cd evals && \
	{ uv run --locked evals replay --provider fake --reports "$$tmp" > "$$tmp/replay.log" 2>&1 || \
	  { cat "$$tmp/replay.log"; exit 1; }; } && \
	uv run --locked evals report "$$tmp"/*.json --out "$$tmp/EVALS.md" && \
	test -s "$$tmp/EVALS.md" && tail -1 "$$tmp/replay.log" && rm -rf "$$tmp"

eval-report: ## Write EVALS.md from every report in evals/reports (or REPORTS="a.json b.json")
	cd evals && uv run --locked evals report $(abspath $(or $(REPORTS),$(wildcard evals/reports/*.json)))

# Rebuild one service, record it in the deploy log and as a Grafana annotation;
# e.g. `make deploy SERVICE=payment-service VERSION=1.2.0` (VERSION is optional).
deploy: env-check ## Redeploy SERVICE (optional VERSION) and record it in the deploy log
	@test -n "$(SERVICE)" || { echo "Set SERVICE=<name>, e.g. make deploy SERVICE=order-service"; exit 1; }
	./scripts/deploy.sh $(SERVICE) $(VERSION)

# OSV reads uv.lock and package-lock.json completely, but resolves only part of a
# Spring Boot pom, so Maven lists each Java service's runtime jars and
# scripts/maven-sbom.py hands OSV that exact list. Fails on any known vulnerability.
audit: ## Scan every dependency (Python, npm, Java runtime jars) for known vulnerabilities with OSV-Scanner
	@for s in $(JAVA_SERVICES); do \
	  (cd services/$$s && $(MVN_ENV) ./mvnw -B -q dependency:list -DincludeScope=runtime -DoutputFile=target/runtime-deps.txt) || exit 1; \
	  python3 scripts/maven-sbom.py services/$$s/target/runtime-deps.txt > services/$$s/target/runtime.cdx.json || exit 1; \
	done
	$(OSV) scan source -r /src
	$(OSV) scan source $(foreach s,$(JAVA_SERVICES),-L /src/services/$(s)/target/runtime.cdx.json)

fmt: ## Format code
	@for s in $(JAVA_SERVICES); do (cd services/$$s && MAVEN_OPTS="-Xmx512m" ./mvnw -B -q spotless:apply) || exit 1; done
	@for p in $(PYTHON_PROJECTS); do (cd $$p && uv run --locked ruff format . && uv run --locked ruff check --fix .) || exit 1; done

lint: env-check $(CONSOLE_DEPS) ## Validate Compose and shell scripts, check formatting, ruff, mypy, ESLint and tsc
	$(ALL) config --quiet
	@for f in $(SHELL_SCRIPTS); do bash -n "$$f" || exit 1; done
	@for s in $(JAVA_SERVICES); do (cd services/$$s && MAVEN_OPTS="-Xmx512m" ./mvnw -B -q spotless:check) || exit 1; done
	@for p in $(PYTHON_PROJECTS); do (cd $$p && uv run --locked ruff format --check . && uv run --locked ruff check . && uv run --locked mypy src tests) || exit 1; done
	cd console && npm run lint
	@echo "lint ok"
