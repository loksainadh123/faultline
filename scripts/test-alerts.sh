#!/usr/bin/env bash
# Live alerting test; run `make up-obs` first.
# Stops inventory-service and checks the whole path: Prometheus sees it down,
# the ServiceDown rule fires, Alertmanager delivers it to the agent's address,
# and after a restart the alert is delivered again as resolved. A throwaway
# receiver answers as `agent`. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

TIMEOUT_S=${TIMEOUT_S:-180}
RECEIVER="docker compose --profile alert-test"
SERVICE=inventory-service

restore() {
  # Leave the stack as we found it, also when a check fails or on Ctrl-C.
  dc start "$SERVICE" >/dev/null 2>&1 || true
  $RECEIVER rm -sf alert-receiver >/dev/null 2>&1 || true
}
trap restore EXIT

# Prints "yes" once the receiver got a notification with this status for
# ServiceDown on $SERVICE.
delivered() { # delivered <firing|resolved>
  $RECEIVER logs --no-log-prefix alert-receiver 2>/dev/null | python3 -c "
import json, sys
for line in sys.stdin:
    try:
        payload = json.loads(line)
    except ValueError:
        continue
    for alert in payload.get('alerts', []):
        labels = alert['labels']
        if (labels.get('alertname'), labels.get('job'), alert['status']) == ('ServiceDown', sys.argv[1], sys.argv[2]):
            print('yes')
            sys.exit()" "$SERVICE" "$1"
}
wait_delivered() { # wait_delivered <status>; prints seconds taken, or "timeout"
  local start=$SECONDS
  while [ $((SECONDS - start)) -lt "$TIMEOUT_S" ]; do
    if [ "$(delivered "$1")" = yes ]; then
      echo $((SECONDS - start))
      return
    fi
    sleep 2
  done
  echo timeout
}

echo "Alerting, end to end"
expect_ok "Alertmanager is ready" curl -fsS http://127.0.0.1:9093/-/ready
expect_ok "Prometheus loaded the alert rules" \
  sh -c "curl -fsS http://127.0.0.1:9090/api/v1/rules | grep -q '\"name\":\"ServiceDown\"'"
$RECEIVER up -d alert-receiver >/dev/null 2>&1
expect_eq "no ServiceDown for $SERVICE before the test" "" "$(delivered firing)"

echo "  stopping $SERVICE"
dc stop "$SERVICE" >/dev/null 2>&1
took=$(wait_delivered firing)
expect_ok "ServiceDown for $SERVICE delivered to the agent's webhook (${took}s)" test "$took" != timeout

echo "  starting $SERVICE"
dc start "$SERVICE" >/dev/null 2>&1
took=$(wait_delivered resolved)
expect_ok "resolved notification delivered (${took}s)" test "$took" != timeout

finish
