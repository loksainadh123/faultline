#!/usr/bin/env bash
# "Deploys" one service of the running stack: rebuilds its image, replaces its
# container, waits until it is healthy, then records the deploy in the deploy
# log (faultline.deploys) and as a Grafana annotation, so incidents can be
# lined up with recent changes. Compatible with macOS's bash 3.2.
#
# Usage: scripts/deploy.sh <service> [version]
#   version defaults to the short git commit, with "-dirty" if the working tree
#   has uncommitted changes (the image then doesn't match the commit exactly).
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICES="order-service payment-service inventory-service notification-service"
GRAFANA=http://127.0.0.1:3000

usage() {
  echo "usage: $0 <service> [version]" >&2
  echo "  service: one of $SERVICES" >&2
  exit 2
}
[ $# -ge 1 ] && [ $# -le 2 ] || usage
service=$1
case " $SERVICES " in
  *" $service "*) ;;
  *) echo "unknown service: $service" >&2; usage ;;
esac

git_sha=$(git rev-parse HEAD)
if [ $# -eq 2 ]; then
  version=$2
else
  version=$(git rev-parse --short HEAD)
  if [ -n "$(git status --porcelain)" ]; then version="$version-dirty"; fi
fi
# Keeps the version safe to put in the annotation's JSON (SQL is quoted by psql).
if ! [[ $version =~ ^[A-Za-z0-9._-]{1,64}$ ]]; then
  echo "version must be 1-64 characters of A-Z a-z 0-9 . _ -" >&2
  exit 2
fi

set -a
# shellcheck source=/dev/null
source .env
set +a

dc() { docker compose --profile core "$@"; }

# Keep span export as the running container has it: on after `make up-obs`,
# off after `make up-core`. Otherwise Compose would fall back to the default
# (off) and a deploy would silently stop the service's traces.
traces=false
container=$(dc ps -q "$service")
if [ -n "$container" ]; then
  traces=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$container" |
    sed -n 's/^TRACES_EXPORT_ENABLED=//p')
fi

echo "deploying $service $version (traces export: ${traces:-false})"
# --force-recreate: a deploy always starts a new container, even when the image
# and config are unchanged, so the recorded time is a real restart.
# --no-deps: touch only this service.
TRACES_EXPORT_ENABLED=${traces:-false} \
  dc up -d --build --no-deps --force-recreate --wait --wait-timeout 180 "$service"

# Inserted only after the container is healthy, so deployed_at is when the new
# version began serving. psql's :'var' quoting keeps the values out of the SQL.
# The password reaches psql through the environment (-e PGPASSWORD without a
# value), so it never appears in a command line.
sql="$(cat infra/postgres/deploys.sql)
INSERT INTO deploys (service, version, git_sha)
VALUES (:'service', :'version', :'git_sha')
RETURNING id, (extract(epoch FROM deployed_at) * 1000)::bigint;"
row=$(printf '%s\n' "$sql" |
  PGPASSWORD=$FAULTLINE_DB_PASSWORD dc exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U faultline_svc -d faultline -v ON_ERROR_STOP=1 -q -tA -F ' ' \
    -v service="$service" -v version="$version" -v git_sha="$git_sha" \
    -c 'SET client_min_messages = warning' -f -)
read -r deploy_id deployed_ms <<<"$row"
echo "recorded deploy #$deploy_id"

# Org-wide annotation tagged "deploy" and the service name: every dashboard's
# "Deploys" annotation query shows it as a marker at deployed_at.
if ! curl -fsS -o /dev/null "$GRAFANA/api/health" 2>/dev/null; then
  echo "WARN: Grafana is not running; the deploy is recorded without an annotation" >&2
  exit 0
fi
body=$(printf '{"time":%s,"tags":["deploy","%s"],"text":"Deployed %s %s (%s)"}' \
  "$deployed_ms" "$service" "$service" "$version" "${git_sha:0:12}")
# curl reads the credentials from a config on stdin, not from its arguments.
password=${GRAFANA_ADMIN_PASSWORD//\\/\\\\}
password=${password//\"/\\\"}
printf 'user = "admin:%s"\n' "$password" |
  curl -fsS -o /dev/null -K - -H 'Content-Type: application/json' \
    -d "$body" "$GRAFANA/api/annotations"
echo "annotated in Grafana"
