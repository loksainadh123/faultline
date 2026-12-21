#!/usr/bin/env bash
# Live check of human-approved remediation (ADR 0017); run `make up-agent` with
# LLM_PROVIDER=fake first. The scripted diagnosis always names payment-service, so:
#   1. set a harmless test flag on payment-service (no code reads it);
#   2. send a synthetic alert; the agent diagnoses it and proposes turning the flag off;
#   3. check a decision without the console's header is refused, then approve;
#   4. a real executor, started here, runs it: the flag is gone from the file, and the
#      audit log shows proposed, approved, started, succeeded;
#   5. check the executor's database role cannot rewrite the audit log.
# Leaves payment-service's flags file as it found it. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

AGENT_URL=${AGENT_URL:-http://127.0.0.1:8086}
TIMEOUT_S=${TIMEOUT_S:-120}
FLAGS_FILE=.chaos/flags/payment-service.json
FLAG=faultline_smoke

set -a
# shellcheck source=/dev/null
source .env
set +a

field() { # field <python expression over `d`>; reads JSON on stdin
  python3 -c "import json, sys; d = json.load(sys.stdin); print($1)"
}

provider=$(docker compose --profile core --profile obs --profile agent exec -T agent \
  printenv LLM_PROVIDER 2>/dev/null || true)
if [ "$provider" != fake ]; then
  echo "This check needs the agent on the scripted model: LLM_PROVIDER=fake make up-agent" >&2
  echo "(the agent runs with LLM_PROVIDER=${provider:-unknown})" >&2
  exit 1
fi
# Any other flag would be proposed too, and turned off: refuse to touch a stack
# that is in the middle of a fault.
before=$(cat "$FLAGS_FILE" 2>/dev/null || echo '{}')
if [ "$(echo "$before" | field 'len(d)')" != 0 ]; then
  echo "payment-service has flags set ($FLAGS_FILE); revert the fault first" >&2
  exit 1
fi

log=$(mktemp)
executor_pid=""
cleanup() {
  if [ -n "$executor_pid" ]; then
    kill "$executor_pid" 2>/dev/null || true
    # Its exit status is the signal's; this check's is the checks'.
    wait "$executor_pid" 2>/dev/null || true
  fi
  # Whatever happened, payment-service's flags go back to what they were.
  python3 - "$FLAGS_FILE" "$before" <<'PY'
import os, sys, tempfile
path, content = sys.argv[1:]
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    f.write(content.strip() + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
  rm -f "$log"
}
trap cleanup EXIT

echo "Remediation: propose, approve, execute"
python3 - "$FLAGS_FILE" "$FLAG" <<'PY'
import json, os, sys, tempfile
path, flag = sys.argv[1:]
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump({flag: True}, f)
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY

run_id=$(date +%s)
alert() { # alert <firing|resolved>
  python3 - "$1" "remediation-smoke-$run_id" <<'PY' |
import json, sys
status, service = sys.argv[1:]
print(json.dumps({"version": "4", "status": status, "receiver": "agent", "alerts": [{
    "status": status,
    "labels": {"alertname": "RemediationSmokeTest", "job": service, "severity": "warning"},
    "annotations": {"summary": f"{service}: synthetic alert from smoke-remediation.sh"},
    "startsAt": "2026-01-01T00:00:00Z",
    "endsAt": "2026-01-01T00:05:00Z" if status == "resolved" else "0001-01-01T00:00:00Z",
    "fingerprint": service,
}]}))
PY
    curl -fsS -X POST -H 'content-type: application/json' --data @- "$AGENT_URL/alerts"
}
incident=$(alert firing | field 'd["incidents"][0]["id"]')

start=$SECONDS
status=pending
while [ $((SECONDS - start)) -lt "$TIMEOUT_S" ]; do
  status=$(curl -fsS "$AGENT_URL/incidents/$incident" | field 'd["status"]')
  case $status in pending | investigating) sleep 3 ;; *) break ;; esac
done
detail=$(curl -fsS "$AGENT_URL/incidents/$incident")
expect_eq "the agent proposed one action" "1" "$(echo "$detail" | field 'len(d["actions"])')"
expect_eq "to turn the test flag off on payment-service" \
  "unset_flags payment-service {'$FLAG': True}" \
  "$(echo "$detail" | field 'd["actions"][0]["kind"] + " " + d["actions"][0]["service"] + " " + str(d["actions"][0]["flags"])')"
action=$(echo "$detail" | field 'd["actions"][0]["id"]')

decision='{"operator": "smoke-remediation", "note": "scripted check"}'
expect_eq "a decision without the console header is refused" "403" \
  "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'content-type: application/json' \
    --data "$decision" "$AGENT_URL/actions/$action/approve")"
expect_eq "a request for another host is refused" "400" \
  "$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: evil.example' "$AGENT_URL/incidents")"
expect_eq "the operator approves it" "approved" \
  "$(curl -fsS -X POST -H 'content-type: application/json' -H 'X-Faultline-Console: 1' \
    --data "$decision" "$AGENT_URL/actions/$action/approve" | field 'd["status"]')"

# exec: uv becomes this subshell's process, so killing $! stops it, and uv passes the
# signal on to the executor.
(cd agent && FLAGS_DIR="$PWD/../.chaos/flags" REPO_ROOT="$PWD/.." \
  exec uv run --locked python -m incident_agent.executor) >"$log" 2>&1 &
executor_pid=$!

start=$SECONDS
state=approved
while [ $((SECONDS - start)) -lt 60 ]; do
  state=$(curl -fsS "$AGENT_URL/incidents/$incident" | field 'd["actions"][0]["status"]')
  case $state in approved | running) sleep 1 ;; *) break ;; esac
done
detail=$(curl -fsS "$AGENT_URL/incidents/$incident")
expect_eq "the executor ran it" "succeeded" "$state"
echo "  result: $(echo "$detail" | field 'd["actions"][0]["result"]')"
expect_eq "the flag is gone from payment-service's file" "{}" \
  "$(field 'json.dumps(d)' <"$FLAGS_FILE")"
expect_eq "the audit trail" \
  "proposed:agent approved:operator:smoke-remediation started:executor succeeded:executor" \
  "$(echo "$detail" | field '" ".join(":".join([e["event"], e["actor_kind"]] + ([e["actor"]] if e["actor_kind"] == "operator" else [])) for e in d["audit"])')"
expect_fail "the executor's role cannot delete the audit log" \
  psql_as executor_svc "$EXECUTOR_DB_PASSWORD" agent "DELETE FROM audit_log"
expect_fail "nor approve an action itself" \
  psql_as executor_svc "$EXECUTOR_DB_PASSWORD" agent \
  "UPDATE actions SET status = 'approved', decided_by = 'executor' WHERE id = '$action'"

alert resolved >/dev/null
if [ "$failures" -gt 0 ]; then
  echo "executor log:"
  cat "$log"
fi
finish
