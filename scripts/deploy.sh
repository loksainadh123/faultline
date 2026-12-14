#!/usr/bin/env bash
# "Deploys" one service of the running stack: optionally changes its feature
# flags, rebuilds its image, replaces its container, waits until it is healthy,
# then records the deploy in the deploy log (faultline.deploys) and as a Grafana
# annotation, so incidents can be lined up with recent changes. Compatible with
# macOS's bash 3.2.
#
# Usage: scripts/deploy.sh <service> [version] [--flag name=value]... [--unset-flag name]...
#   version defaults to the short git commit, with "-dirty" if the working tree
#   has uncommitted changes (the image then doesn't match the commit exactly).
#   A flag value is true, false or a whole number; changes go to the service's
#   flags file (.chaos/flags/<service>.json) and to the row's changed_flags.
set -euo pipefail
cd "$(dirname "$0")/.."

SERVICES="order-service payment-service inventory-service notification-service"
GRAFANA=http://127.0.0.1:3000
FLAGS_DIR=.chaos/flags

usage() {
  echo "usage: $0 <service> [version] [--flag name=value]... [--unset-flag name]..." >&2
  echo "  service: one of $SERVICES" >&2
  exit 2
}
fail() { echo "$1" >&2; exit 2; }

# Flag names and values are checked so strictly that they can be put into JSON and
# the annotation text as they are.
check_flag_name() {
  [[ $1 =~ ^[a-z][a-z0-9_]{0,63}$ ]] || fail "flag name must match [a-z][a-z0-9_]{0,63}: $1"
}

service="" version="" changes="" changes_text=""
add_change() { # add_change <name> <json value> <text>
  changes="${changes:+$changes,}\"$1\":$2"
  changes_text="${changes_text:+$changes_text, }$3"
}
while [ $# -gt 0 ]; do
  case $1 in
    --flag)
      [ $# -ge 2 ] || usage
      name=${2%%=*} value=${2#*=}
      check_flag_name "$name"
      [[ $2 == *=* && $value =~ ^(true|false|-?[0-9]{1,12})$ ]] ||
        fail "flag value must be true, false or a whole number: $2"
      add_change "$name" "$value" "$name=$value"
      shift 2 ;;
    --unset-flag)
      [ $# -ge 2 ] || usage
      check_flag_name "$2"
      add_change "$2" null "$2 unset"
      shift 2 ;;
    -*) usage ;;
    *)
      if [ -z "$service" ]; then service=$1
      elif [ -z "$version" ]; then version=$1
      else usage
      fi
      shift ;;
  esac
done
[ -n "$service" ] || usage
case " $SERVICES " in
  *" $service "*) ;;
  *) echo "unknown service: $service" >&2; usage ;;
esac

git_sha=$(git rev-parse HEAD)
if [ -z "$version" ]; then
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

# Redeploy with the Compose files the running container was created from: in chaos
# mode (docker-compose.chaos.yml) its connections go through Toxiproxy, and a plain
# `docker compose` would silently route them directly again.
COMPOSE_ARGS=(--profile core)
container=$(docker compose --profile core ps -q "$service")
if [ -n "$container" ]; then
  files=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$container")
  IFS=',' read -r -a file_list <<<"$files"
  for f in "${file_list[@]}"; do
    COMPOSE_ARGS+=(-f "$f")
    case $f in *docker-compose.chaos.yml) COMPOSE_ARGS+=(--profile chaos) ;; esac
  done
fi
dc() { docker compose "${COMPOSE_ARGS[@]}" "$@"; }

# Keep span export as the running container has it: on after `make up-obs`,
# off after `make up-core`. Otherwise Compose would fall back to the default
# (off) and a deploy would silently stop the service's traces.
traces=false
if [ -n "$container" ]; then
  traces=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$container" |
    sed -n 's/^TRACES_EXPORT_ENABLED=//p')
fi

flags_file=$FLAGS_DIR/$service.json
backup=""
restore_flags() {
  # A deploy that never became healthy must not leave its flags behind unrecorded.
  if [ -n "$backup" ]; then
    if [ -s "$backup" ]; then mv "$backup" "$flags_file"; else rm -f "$flags_file" "$backup"; fi
    echo "deploy failed: flags of $service restored" >&2
  fi
}
if [ -n "$changes" ]; then
  mkdir -p "$FLAGS_DIR"
  backup=$(mktemp "$FLAGS_DIR/.backup.XXXXXX")
  [ ! -f "$flags_file" ] || cp "$flags_file" "$backup"
  chmod 644 "$backup" # mktemp makes it private; the services must be able to read it back
  trap restore_flags EXIT
  # Written to a temporary file and renamed, so a service never reads half a file.
  python3 - "$flags_file" "{$changes}" <<'PY'
import json, os, sys, tempfile
path, changes = sys.argv[1], json.loads(sys.argv[2])
try:
    with open(path) as f:
        flags = json.load(f)
except FileNotFoundError:
    flags = {}
for name, value in changes.items():
    if value is None:
        flags.pop(name, None)
    else:
        flags[name] = value
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
with os.fdopen(fd, "w") as f:
    json.dump(flags, f, sort_keys=True)
os.chmod(tmp, 0o644)  # the services run as another user and only need to read it
os.replace(tmp, path)
PY
fi

echo "deploying $service $version (traces export: ${traces:-false}${changes_text:+; flags: $changes_text})"
# --force-recreate: a deploy always starts a new container, even when the image
# and config are unchanged, so the recorded time is a real restart.
# --no-deps: touch only this service.
TRACES_EXPORT_ENABLED=${traces:-false} \
  dc up -d --build --no-deps --force-recreate --wait --wait-timeout 180 "$service"
if [ -n "$backup" ]; then rm -f "$backup"; backup=""; fi

# Inserted only after the container is healthy, so deployed_at is when the new
# version began serving. psql's :'var' quoting keeps the values out of the SQL.
# The password reaches psql through the environment (-e PGPASSWORD without a
# value), so it never appears in a command line.
sql="$(cat infra/postgres/deploys.sql)
INSERT INTO deploys (service, version, git_sha, changed_flags)
VALUES (:'service', :'version', :'git_sha', :'changed_flags')
RETURNING id, (extract(epoch FROM deployed_at) * 1000)::bigint;"
row=$(printf '%s\n' "$sql" |
  PGPASSWORD=$FAULTLINE_DB_PASSWORD dc exec -T -e PGPASSWORD postgres \
    psql -h 127.0.0.1 -U faultline_svc -d faultline -v ON_ERROR_STOP=1 -q -tA -F ' ' \
    -v service="$service" -v version="$version" -v git_sha="$git_sha" \
    -v changed_flags="{$changes}" \
    -c 'SET client_min_messages = warning' -f -)
read -r deploy_id deployed_ms <<<"$row"
echo "recorded deploy #$deploy_id"

# Org-wide annotation tagged "deploy" and the service name: every dashboard's
# "Deploys" annotation query shows it as a marker at deployed_at.
if ! curl -fsS -o /dev/null "$GRAFANA/api/health" 2>/dev/null; then
  echo "WARN: Grafana is not running; the deploy is recorded without an annotation" >&2
  exit 0
fi
body=$(printf '{"time":%s,"tags":["deploy","%s"],"text":"Deployed %s %s (%s)%s"}' \
  "$deployed_ms" "$service" "$service" "$version" "${git_sha:0:12}" \
  "${changes_text:+, flags: $changes_text}")
# curl reads the credentials from a config on stdin, not from its arguments.
password=${GRAFANA_ADMIN_PASSWORD//\\/\\\\}
password=${password//\"/\\\"}
printf 'user = "admin:%s"\n' "$password" |
  curl -fsS -o /dev/null -K - -H 'Content-Type: application/json' \
    -d "$body" "$GRAFANA/api/annotations"
echo "annotated in Grafana"
