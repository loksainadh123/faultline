#!/usr/bin/env bash
# Smoke test for the MCP tool server; run `make up-agent` first.
# Sends one traced order so every counter exists, then calls every tool over HTTP
# (scripts/check_mcp_tools.py), checks that tool calls are logged with their
# tool_call_id, that foreign Host headers are refused, that the container is capped
# and that its database roles can only do what they are for.
# Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

MCP=http://127.0.0.1:8087
# Its dependencies (Prometheus, Loki, Tempo and Postgres) live in the obs and core
# profiles, so Compose needs those alongside, as in the Makefile's AGENT.
agent() { docker compose --profile core --profile obs --profile agent "$@"; }

echo "Container"
id=$(agent ps -q mcp-observability)
limit=$(docker inspect -f '{{.HostConfig.Memory}}' "$id" 2>/dev/null || echo 0)
expect_ok "mcp-observability has a mem_limit (${limit} bytes)" test "$limit" -gt 0
expect_eq "mcp-observability cannot swap" "$limit" "$(docker inspect -f '{{.HostConfig.MemorySwap}}' "$id" 2>/dev/null)"
expect_eq "mcp-observability publishes ports on 127.0.0.1 only" "" \
  "$(docker port "$id" 2>/dev/null | grep -v ' -> 127\.0\.0\.1:' || true)"
expect_eq "runs as a non-root user" "app" "$(agent exec -T mcp-observability whoami)"
expect_ok "topology.yaml is mounted read-only" \
  agent exec -T mcp-observability sh -c '! test -w /etc/faultline/topology.yaml'

echo "HTTP"
expect_eq "GET /health is UP" '{"status":"UP"}' "$(curl -fsS "$MCP/health")"
expect_eq "a foreign Host header is refused (DNS rebinding protection)" "421" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$MCP/mcp" -H 'Host: evil.example' \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')"
# Three idle connections plus this request reach the limit of 4 open connections.
expect_eq "a fourth concurrent connection is refused (concurrency cap)" "503" "$(python3 -c "
import socket, urllib.error, urllib.request
idle = [socket.create_connection(('127.0.0.1', 8087)) for _ in range(3)]
try:
    print(urllib.request.urlopen('$MCP/health', timeout=5).status)
except urllib.error.HTTPError as e:
    print(e.code)
")"
expect_eq "once they close, requests are served again" '{"status":"UP"}' "$(curl -fsS "$MCP/health")"

echo "Database role"
reader() { psql_as mcp_reader "$MCP_DB_PASSWORD" "$1" "$2"; }
expect_ok "mcp_reader can read the deploy log" reader faultline "SELECT count(*) FROM deploys"
expect_eq "mcp_reader transactions are read-only by default" "on" \
  "$(reader faultline "SHOW default_transaction_read_only")"
expect_fail "mcp_reader cannot write, even in a read-write transaction" reader faultline \
  "BEGIN READ WRITE; DELETE FROM deploys; ROLLBACK"
expect_fail "mcp_reader cannot connect to a service database" reader orders "SELECT 1"
expect_ok "the runbook index is not empty" test "$(reader faultline "SELECT count(*) FROM runbook_chunks")" -gt 0
indexer() { psql_as runbook_indexer "$RUNBOOK_DB_PASSWORD" "$1" "$2"; }
expect_fail "runbook_indexer cannot read the deploy log" indexer faultline "SELECT 1 FROM deploys"
expect_fail "runbook_indexer cannot drop the runbook index" indexer faultline \
  "BEGIN; DROP TABLE runbook_chunks; ROLLBACK"
expect_fail "runbook_indexer cannot connect to a service database" indexer orders "SELECT 1"

echo "Tools"
# Two orders, one scrape apart, so every rate the templates use has an increase to show
# even on a freshly restarted service: a labelled series (an HTTP route and status, say)
# is created by its first request, and a series that first appears at 1 has no rate.
# The second carries a known trace id, for get_trace.
order() {
  curl -fsS -o /dev/null -X POST http://127.0.0.1:8081/orders \
    -H 'Content-Type: application/json' "$@" \
    -d '{"customer_id":"smoke-mcp","items":[{"sku":"SKU-0001","quantity":1}]}'
}
order
sleep 20 # longer than the 15 s scrape interval
trace_id=$(python3 -c "import uuid; print(uuid.uuid4().hex)")
order -H "traceparent: 00-${trace_id}-00f067aa0ba902b7-01"
# Wait for two scrapes of what the second order counted.
sleep 35
status=0
python3 scripts/check_mcp_tools.py "$MCP/mcp" "$trace_id" || status=$?
report "every tool and template answers with data" "$status"

echo "Logging"
call_id=$(curl -fsS -X POST "$MCP/mcp" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_service_topology","arguments":{}}}' |
  python3 -c "import json, sys; print(json.load(sys.stdin)['result']['structuredContent']['tool_call_id'])")
logged=$(agent logs --no-log-prefix mcp-observability 2>/dev/null | grep "\"$call_id\"" | python3 -c "
import json, sys
line = json.loads(sys.stdin.readline())
print(line['tool'], line['outcome'], 'duration_ms' in line, line['result_bytes'] > 0)" || true)
expect_eq "the call is logged as JSON with its tool_call_id" "get_service_topology ok True True" "$logged"

finish
