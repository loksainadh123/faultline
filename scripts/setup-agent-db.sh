#!/usr/bin/env bash
# Creates or updates the agent's database roles and tables: the incident agent's
# own database and role, agent_svc, and the remediation executor's role,
# executor_svc (infra/postgres/agent-db.sql); then, in the
# faultline database, mcp_reader, the MCP server's read-only role
# (infra/postgres/mcp-reader.sql), and runbook search's table and runbook_indexer,
# its writer (infra/postgres/runbook-index.sql). Idempotent; `make up-agent` runs it on every
# start. Passwords reach psql through the environment (-e without a value), never on
# a command line. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a
: "${MCP_DB_PASSWORD:?set it in .env}"
: "${RUNBOOK_DB_PASSWORD:?set it in .env}"
: "${AGENT_DB_PASSWORD:?set it in .env}"
: "${EXECUTOR_DB_PASSWORD:?set it in .env (see .env.example)}"

docker compose --profile core exec -T -e AGENT_DB_PASSWORD -e EXECUTOR_DB_PASSWORD \
  -w /etc/faultline/postgres postgres psql -U postgres -d postgres -q -f agent-db.sql

for file in mcp-reader.sql runbook-index.sql; do
  docker compose --profile core exec -T -e MCP_DB_PASSWORD -e RUNBOOK_DB_PASSWORD \
    -w /etc/faultline/postgres postgres psql -U postgres -d faultline -q -f "$file"
done
echo "agent_svc, executor_svc, mcp_reader and runbook_indexer are set up"
