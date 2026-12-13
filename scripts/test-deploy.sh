#!/usr/bin/env bash
# Live test of the deploy log; run `make up-obs` first.
# Deploys notification-service through scripts/deploy.sh and checks that the
# service came back as a new, healthy container with the same tracing setting,
# that exactly one row was recorded, and that Grafana shows the deploy marker.
# Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

GRAFANA=http://127.0.0.1:3000
SERVICE=notification-service
version="test-$(date +%s)"
started_ms=$(($(date +%s) * 1000))

faultline_sql() { psql_as faultline_svc "$FAULTLINE_DB_PASSWORD" faultline "$1"; }
traces_env() {
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" |
    sed -n 's/^TRACES_EXPORT_ENABLED=//p'
}

echo "Deploy log"
# Highest row id before the test (0 while deploy.sh hasn't created the table
# yet): ids grow, so newer rows are exactly those above it.
last_id=0
if [ "$(faultline_sql "SELECT to_regclass('deploys') IS NOT NULL")" = "t" ]; then
  last_id=$(faultline_sql "SELECT coalesce(max(id), 0) FROM deploys")
fi
expect_fail "deploy.sh refuses a service outside the allowlist" ./scripts/deploy.sh postgres
expect_fail "deploy.sh refuses an unsafe version" \
  ./scripts/deploy.sh "$SERVICE" "1.0'; DROP TABLE deploys; --"

before=$(dc ps -q "$SERVICE")
traces_before=$(traces_env "$before")
status=0
./scripts/deploy.sh "$SERVICE" "$version" || status=$?
report "deploy.sh $SERVICE $version" "$status"

after=$(dc ps -q "$SERVICE")
expect_ok "a new container replaced the old one" test "$before" != "$after"
expect_eq "new container is healthy" "healthy" \
  "$(docker inspect -f '{{.State.Health.Status}}' "$after" 2>&1 || true)"
expect_eq "traces export kept as before ($traces_before)" "$traces_before" \
  "$(traces_env "$after")"

# Counting every new row also proves the refused calls above recorded nothing.
expect_eq "exactly one deploy recorded during the test" "1" \
  "$(faultline_sql "SELECT count(*) FROM deploys WHERE id > $last_id" 2>&1 || true)"
expect_eq "row has service, version, commit and empty changed_flags" \
  "$SERVICE|$version|$(git rev-parse HEAD)|{}" \
  "$(faultline_sql "SELECT service, version, git_sha, changed_flags FROM deploys
                    WHERE version = '$version'" 2>&1 || true)"

echo "Grafana"
deployed_ms=$(faultline_sql "SELECT (extract(epoch FROM deployed_at) * 1000)::bigint
                             FROM deploys WHERE version = '$version'" 2>/dev/null || true)
expect_eq "annotation tagged deploy + $SERVICE at the deploy time" "$deployed_ms" \
  "$(curl -fsS "$GRAFANA/api/annotations?tags=deploy&tags=$SERVICE&from=$started_ms" |
    python3 -c "
import json, sys
hits = [a for a in json.load(sys.stdin) if '$version' in a.get('text', '')]
print(hits[0]['time'] if len(hits) == 1 else '')" 2>&1 || true)"
for uid in faultline-services faultline-messaging faultline-resources; do
  expect_eq "$uid shows deploy annotations" "yes" \
    "$(curl -fsS "$GRAFANA/api/dashboards/uid/$uid" | python3 -c "
import json, sys
queries = json.load(sys.stdin)['dashboard']['annotations']['list']
print('yes' if any(q.get('enable') and 'deploy' in q.get('target', {}).get('tags', [])
                   for q in queries) else 'no')" 2>&1 || true)"
done

finish
