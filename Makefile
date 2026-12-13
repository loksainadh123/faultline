# Faultline developer entry points. A target is added in the phase that makes it
# work, so every target listed here does something real. `make` lists them.

SHELL := /bin/bash
.DEFAULT_GOAL := help

COMPOSE := docker compose
CORE := $(COMPOSE) --profile core
# "*" enables every profile, so down/logs also reach services from later phases.
ALL := $(COMPOSE) --profile '*'
SHELL_SCRIPTS := $(wildcard scripts/*.sh infra/*/*.sh infra/*/*/*.sh)
JAVA_SERVICES := order-service

# Maven runs on the host: cap its heap so a build doesn't squeeze an 8 GB laptop.
# Testcontainers reuse keeps test databases/brokers running between test runs.
MVN_ENV := MAVEN_OPTS="-Xmx512m" TESTCONTAINERS_REUSE_ENABLE=true

.PHONY: help env-check up-core down logs mem test test-infra test-order fmt lint

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

env-check:
	@test -f .env || { echo "No .env file. Run: cp .env.example .env (then edit it)"; exit 1; }

# redpanda-init is a one-shot job. `up --wait` treats any container that exits
# as a failure (even with code 0), so run the job on its own first; `run` also
# starts Redpanda and waits for it. Then (re)build and start the long-running
# services; unchanged images rebuild from cache in seconds.
up-core: env-check ## Create topics, build and start the core stack, wait until healthy
	$(CORE) run --rm redpanda-init
	$(CORE) up -d --wait --build --scale redpanda-init=0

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
test: test-order ## Run every service test suite, one after another (no stack needed)

test-order: ## order-service: unit, integration and contract tests
	cd services/order-service && $(MVN_ENV) ./mvnw -B verify

test-infra: env-check ## Smoke-test the running core stack (run `make up-core` first)
	./scripts/smoke-core.sh

fmt: ## Format code
	@for s in $(JAVA_SERVICES); do (cd services/$$s && MAVEN_OPTS="-Xmx512m" ./mvnw -B -q spotless:apply) || exit 1; done

lint: env-check ## Validate Compose, shell scripts and code formatting
	$(ALL) config --quiet
	@for f in $(SHELL_SCRIPTS); do bash -n "$$f" || exit 1; done
	@for s in $(JAVA_SERVICES); do (cd services/$$s && MAVEN_OPTS="-Xmx512m" ./mvnw -B -q spotless:check) || exit 1; done
	@echo "lint ok"
