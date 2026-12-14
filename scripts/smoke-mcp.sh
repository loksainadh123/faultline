#!/usr/bin/env bash
# Smoke test for the MCP tool server; run `make up-agent` first.
# Sends one order so every counter exists, then calls every tool over HTTP
# (scripts/check_mcp_tools.py), checks that tool calls are logged with their
# tool_call_id, that foreign Host headers are refused and that the container is
# capped. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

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

echo "Tools"
# One order, so request, consumer and pool counters all exist for the 5-minute window.
curl -fsS -o /dev/null -X POST http://127.0.0.1:8081/orders \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"smoke-mcp","items":[{"sku":"SKU-0001","quantity":1}]}'
# Wait for two scrapes of the counters that order creates.
sleep 35
status=0
python3 scripts/check_mcp_tools.py "$MCP/mcp" || status=$?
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
