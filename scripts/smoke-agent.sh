#!/usr/bin/env bash
# Live check of the incident agent; run `make up-agent` first.
# Posts a synthetic Alertmanager notification to the agent, waits for the
# investigation and checks what was stored: a tool call over MCP with its
# tool_call_id, and a diagnosis whose evidence went through verification. With
# LLM_PROVIDER=fake (CI) the scripted answer is checked exactly; with a real model
# the diagnosis is printed, not judged: the alert is synthetic, so there is no right
# answer. Then a repeat of the alert and its resolution. Compatible with macOS's
# bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

AGENT_URL=${AGENT_URL:-http://127.0.0.1:8086}
# The agent waits 30 s for related alerts before it investigates.
TIMEOUT_S=${TIMEOUT_S:-180}
provider=$(docker compose --profile core --profile obs --profile agent exec -T agent \
  printenv LLM_PROVIDER 2>/dev/null || true)
# A service outside the topology joins no real incident, so this one is new.
run_id=$(date +%s)
service="agent-smoke-$run_id"
fingerprint="smoke$run_id"

notification() { # notification <firing|resolved>
  python3 - "$1" "$service" "$fingerprint" <<'PY'
import json, sys
status, service, fingerprint = sys.argv[1:]
print(json.dumps({
    "version": "4", "status": status, "receiver": "agent",
    "alerts": [{
        "status": status,
        "labels": {"alertname": "AgentSmokeTest", "job": service, "severity": "warning"},
        "annotations": {"summary": f"{service}: synthetic alert from smoke-agent.sh"},
        "startsAt": "2026-01-01T00:00:00Z",
        "endsAt": "2026-01-01T00:05:00Z" if status == "resolved" else "0001-01-01T00:00:00Z",
        "fingerprint": fingerprint,
    }],
}))
PY
}
post() { # post <firing|resolved>; prints the response body
  notification "$1" | curl -fsS -X POST -H 'content-type: application/json' --data @- \
    "$AGENT_URL/alerts"
}
field() { # field <python expression over `d`>; reads JSON on stdin
  python3 -c "import json, sys; d = json.load(sys.stdin); print($1)"
}

echo "Incident agent (provider: ${provider:-unknown})"
expect_eq "agent is up" "UP" "$(curl -fsS "$AGENT_URL/health" | field 'd["status"]')"

response=$(post firing)
incident=$(echo "$response" | field 'd["incidents"][0]["id"]')
expect_eq "the alert opened a new incident" "True" "$(echo "$response" | field 'd["incidents"][0]["new"]')"

start=$SECONDS
status=pending
while [ $((SECONDS - start)) -lt "$TIMEOUT_S" ]; do
  status=$(curl -fsS "$AGENT_URL/incidents/$incident" | field 'd["status"]')
  case $status in pending | investigating) sleep 3 ;; *) break ;; esac
done
took=$((SECONDS - start))
expect_ok "the investigation finished (${took}s, status $status)" \
  sh -c "[ '$status' != pending ] && [ '$status' != investigating ]"

detail=$(curl -fsS "$AGENT_URL/incidents/$incident")
summary() { echo "$detail" | field "$1"; }
expect_eq "one investigation stored" "1" "$(summary 'len(d["investigations"])')"
expect_eq "a tool call over MCP got a tool_call_id" "True" \
  "$(summary 'any(c["tool_call_id"].startswith("tc_") for c in d["investigations"][0]["tool_calls"])')"
expect_eq "outcome" "diagnosed" "$(summary 'd["investigations"][0]["outcome"]')"

if [ "$provider" = fake ]; then
  expect_eq "scripted root cause" "payment-service" \
    "$(summary 'd["investigations"][0]["diagnosis"]["root_cause_service"]')"
  expect_eq "its evidence verified against the real tool output" "1.0" \
    "$(summary 'd["investigations"][0]["diagnosis"]["verified_fraction"]')"
  expect_eq "a scripted answer always needs a human" "needs_human" "$status"
else
  echo "  diagnosis (reported, not judged): $(summary '{k: d["investigations"][0]["diagnosis"][k] for k in ("root_cause_service", "category", "confidence", "verified_fraction", "needs_human")} if d["investigations"][0]["diagnosis"] else d["investigations"][0]["error"]')"
  echo "  steps: $(summary 'len(d["investigations"][0]["steps"])'), tool calls: $(summary 'len(d["investigations"][0]["tool_calls"])'), tokens: $(summary 'd["investigations"][0]["input_tokens"] + d["investigations"][0]["output_tokens"]')"
fi

expect_eq "a repeat of the alert joins the same incident" "$incident False" \
  "$(post firing | field 'd["incidents"][0]["id"] + " " + str(d["incidents"][0]["new"])')"
post resolved >/dev/null
expect_ok "the incident resolved with its alert" sh -c \
  "curl -fsS '$AGENT_URL/incidents/$incident' | grep -q '\"resolved_at\":\"'"

finish
