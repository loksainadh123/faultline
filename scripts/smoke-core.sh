#!/usr/bin/env bash
# Smoke test for the `core` profile; run `make up-core` first.
# It checks the behaviour later phases rely on (isolation, limits, topics),
# not only that containers are up. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a

failures=0
report() { # report <description> <exit status>
  if [ "$2" -eq 0 ]; then
    printf '  PASS  %s\n' "$1"
  else
    printf '  FAIL  %s\n' "$1"
    failures=$((failures + 1))
  fi
}
expect_ok() { # expect_ok <description> <command...>
  local desc=$1 status=0
  shift
  "$@" >/dev/null 2>&1 || status=$?
  report "$desc" "$status"
}
expect_fail() { # expect_fail <description> <command...>
  local desc=$1 status=0
  shift
  if "$@" >/dev/null 2>&1; then status=1; fi
  report "$desc" "$status"
}
expect_eq() { # expect_eq <description> <expected> <actual>
  local status=0
  [ "$2" = "$3" ] || status=1
  report "$1 (got: ${3:-<empty>})" "$status"
}

dc() { docker compose --profile core "$@"; }
psql_as() { # psql_as <role> <password> <database> <sql>
  dc exec -T -e PGPASSWORD="$2" postgres \
    psql -h 127.0.0.1 -v ON_ERROR_STOP=1 -U "$1" -d "$3" -tAc "$4"
}
redis() { dc exec -T redis redis-cli --no-auth-warning "$@"; }
rpk() { dc exec -T redpanda rpk "$@"; }

echo "Postgres"
for svc in orders payments inventory notifications faultline; do
  var="$(echo "$svc" | tr '[:lower:]' '[:upper:]')_DB_PASSWORD"
  password=${!var}
  # Services run their own migrations, so the role must be able to create tables.
  expect_ok "${svc}_svc can create a table in ${svc}" \
    psql_as "${svc}_svc" "$password" "$svc" \
    "CREATE TABLE smoke_check(id int); DROP TABLE smoke_check;"
done
expect_fail "orders_svc cannot connect to payments" \
  psql_as orders_svc "$ORDERS_DB_PASSWORD" payments "SELECT 1"
expect_fail "wrong password is rejected" \
  psql_as orders_svc "not-the-password" orders "SELECT 1"
expect_eq "pgvector installed in faultline" "vector" \
  "$(psql_as faultline_svc "$FAULTLINE_DB_PASSWORD" faultline \
    "SELECT extname FROM pg_extension WHERE extname = 'vector'" 2>&1 || true)"
expect_eq "max_connections" "60" \
  "$(psql_as orders_svc "$ORDERS_DB_PASSWORD" orders "SHOW max_connections" 2>&1 || true)"

echo "Redis"
expect_eq "ping with password" "PONG" \
  "$(redis -a "$REDIS_PASSWORD" ping 2>&1 || true)"
expect_eq "ping without password is refused" "NOAUTH" \
  "$(redis ping 2>&1 | awk '{print $1}' || true)"
expect_eq "maxmemory-policy" "noeviction" \
  "$(redis -a "$REDIS_PASSWORD" config get maxmemory-policy 2>&1 | tail -n 1 || true)"

echo "Redpanda"
topic_list=$(rpk topic list 2>&1 || true)
for topic in orders.created payments.succeeded payments.failed payments.dlq; do
  expect_eq "topic $topic has 3 partitions" "3" \
    "$(echo "$topic_list" | awk -v t="$topic" '$1 == t {print $2}')"
done
expect_eq "topic auto-creation disabled" "false" \
  "$(rpk cluster config get auto_create_topics_enabled 2>&1 || true)"

# Round trip on a throwaway topic, so no test message lands on a real topic.
smoke_topic="smoke.check.$$"
payload="smoke-$(date +%s)"
rpk topic create "$smoke_topic" --partitions 1 --replicas 1 >/dev/null 2>&1 || true
echo "$payload" | rpk topic produce "$smoke_topic" >/dev/null 2>&1 || true
expect_eq "produce/consume round trip" "$payload" \
  "$(rpk topic consume "$smoke_topic" --num 1 --offset start --format '%v\n' 2>&1 || true)"
rpk topic delete "$smoke_topic" >/dev/null 2>&1 || true

echo "Memory limits"
for id in $(dc ps -q); do
  name=$(docker inspect -f '{{.Name}}' "$id")
  limit=$(docker inspect -f '{{.HostConfig.Memory}}' "$id")
  expect_ok "${name#/} has a mem_limit (${limit} bytes)" test "$limit" -gt 0
done

echo
if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed"
  exit 1
fi
echo "All checks passed"
