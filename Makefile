# Faultline developer entry points. A target is added in the phase that makes it
# work, so every target listed here does something real. `make` lists them.

SHELL := /bin/bash
.DEFAULT_GOAL := help

COMPOSE := docker compose
CORE := $(COMPOSE) --profile core
# "*" enables every profile, so down/logs also reach services from later phases.
ALL := $(COMPOSE) --profile '*'
SHELL_SCRIPTS := $(wildcard scripts/*.sh infra/*/*.sh infra/*/*/*.sh)

.PHONY: help env-check up-core down logs mem test test-infra lint

help: ## List targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

env-check:
	@test -f .env || { echo "No .env file. Run: cp .env.example .env (then edit it)"; exit 1; }

# redpanda-init is a one-shot job. `up --wait` treats any container that exits
# as a failure (even with code 0), so run the job on its own first; `run` also
# starts Redpanda and waits for it. Then start the long-running services.
up-core: env-check ## Create topics, start Postgres/Redis/Redpanda, wait until healthy
	$(CORE) run --rm redpanda-init
	$(CORE) up -d --wait --scale redpanda-init=0

down: ## Stop all Faultline containers (data volumes are kept)
	$(ALL) down

logs: ## Follow logs; filter with SERVICE=<name>
	$(ALL) logs -f --tail=100 $(SERVICE)

mem: ## Show memory and CPU per Faultline container, once
	@ids=$$(docker ps -q --filter label=com.docker.compose.project=faultline); \
	if [ -z "$$ids" ]; then echo "No Faultline containers running"; else \
	docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.CPUPerc}}' $$ids; fi

test: test-infra ## Run every test suite, one after another

test-infra: env-check ## Smoke-test the running core stack
	./scripts/smoke-core.sh

lint: env-check ## Validate the Compose file and shell script syntax
	$(ALL) config --quiet
	@for f in $(SHELL_SCRIPTS); do bash -n "$$f" || exit 1; done
	@echo "lint ok"
