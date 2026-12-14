#!/usr/bin/env bash
# Creates or updates mcp_reader, the MCP server's read-only database role
# (infra/postgres/mcp-reader.sql). Idempotent; `make up-agent` runs it on every
# start. The password reaches psql through the environment (-e without a value),
# never on a command line. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a
: "${MCP_DB_PASSWORD:?set it in .env}"

docker compose --profile core exec -T -e MCP_DB_PASSWORD -w /etc/faultline/postgres postgres \
  psql -U postgres -d faultline -q -f mcp-reader.sql
echo "mcp_reader can read the deploy log"
