#!/usr/bin/env bash
# Smoke test for the `obs` profile; run `make up-obs` first.
# Follows one order through traces and logs: its trace in Tempo (spans from all
# four services) and its log lines in Loki. Checks that metric exemplars lead to
# traces, that health checks aren't traced, that Grafana's datasources work and
# that every dashboard query runs. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

PROM=http://127.0.0.1:9090
LOKI=http://127.0.0.1:3100
TEMPO=http://127.0.0.1:3200
GRAFANA=http://127.0.0.1:3000
APPS="order-service payment-service inventory-service notification-service"
TIMEOUT_S=${TIMEOUT_S:-60}

# Value of a single-result PromQL query, or empty.
prom_value() {
  curl -fsSG "$PROM/api/v1/query" --data-urlencode "query=$1" |
    python3 -c "import json, sys; r = json.load(sys.stdin)['data']['result']; print(r[0]['value'][1] if r else '')"
}
# Space-separated, sorted service names that have spans in the trace.
tempo_services() {
  curl -fsS "$TEMPO/api/v2/traces/$1" 2>/dev/null | python3 -c "
import json, sys
names = set()
for rs in json.load(sys.stdin).get('trace', {}).get('resourceSpans', []):
    for a in rs['resource']['attributes']:
        if a['key'] == 'service.name':
            names.add(a['value']['stringValue'])
print(' '.join(sorted(names)))" 2>/dev/null || true
}
# Space-separated, sorted services with log lines carrying this trace ID.
loki_services() {
  curl -fsSG "$LOKI/loki/api/v1/query_range" --data-urlencode "since=10m" \
    --data-urlencode "query={service_name=~\".+\"} | trace_id=\"$1\"" |
    python3 -c "
import json, sys
print(' '.join(sorted({s['stream']['service_name'] for s in json.load(sys.stdin)['data']['result']})))"
}
# Waits until "$@" prints the expected text, or the timeout passes; prints the last output.
wait_for() { # wait_for <expected> <command...>
  local expected=$1 got="" deadline=$((SECONDS + TIMEOUT_S))
  shift
  while [ "$SECONDS" -lt "$deadline" ]; do
    got=$("$@" 2>/dev/null || true)
    [ "$got" = "$expected" ] && break
    sleep 2
  done
  echo "$got"
}

ready() { curl -fsS -o /dev/null "$1" && echo ready; }

# Right after `make up-obs` some of these are still starting: Loki answers 503
# for 15 s after it starts, and a restarted service reads up == 0 until its
# next scrape (every 15 s). So these wait, up to TIMEOUT_S.
# Waits until "$@" prints something, or the timeout passes; prints it.
wait_for_any() {
  local got="" deadline=$((SECONDS + TIMEOUT_S))
  while [ -z "$got" ] && [ "$SECONDS" -lt "$deadline" ]; do
    got=$("$@" 2>/dev/null || true)
    [ -n "$got" ] || sleep 2
  done
  echo "$got"
}

echo "Readiness"
expect_eq "Prometheus ready" ready "$(wait_for ready ready "$PROM/-/ready")"
expect_eq "Loki ready" ready "$(wait_for ready ready "$LOKI/ready")"
expect_eq "Tempo ready" ready "$(wait_for ready ready "$TEMPO/ready")"
expect_eq "Grafana healthy" ready "$(wait_for ready ready "$GRAFANA/api/health")"

echo "Containers"
for svc in otel-collector prometheus alertmanager loki tempo grafana; do
  id=$(docker compose --profile obs ps -q "$svc")
  limit=$(docker inspect -f '{{.HostConfig.Memory}}' "$id" 2>/dev/null || echo 0)
  expect_ok "$svc has a mem_limit (${limit} bytes)" test "$limit" -gt 0
  expect_eq "$svc cannot swap" "$limit" "$(docker inspect -f '{{.HostConfig.MemorySwap}}' "$id" 2>/dev/null)"
  # Every published port must be on 127.0.0.1, never on all interfaces.
  exposed=$(docker port "$id" 2>/dev/null | grep -v ' -> 127\.0\.0\.1:' || true)
  expect_eq "$svc publishes ports on 127.0.0.1 only" "" "$exposed"
done

echo "Prometheus"
for job in $APPS redpanda; do
  expect_eq "scrape target $job is up" "1" "$(wait_for 1 prom_value "up{job=\"$job\"}")"
done
expect_ok "Redpanda publishes consumer group lag" \
  test -n "$(prom_value 'count(redpanda_kafka_consumer_group_lag_max)')"

echo "One order, three signals"
trace_id=$(python3 -c "import uuid; print(uuid.uuid4().hex)")
curl -fsS -o /dev/null -X POST http://127.0.0.1:8081/orders \
  -H 'Content-Type: application/json' \
  -H "traceparent: 00-${trace_id}-00f067aa0ba902b7-01" \
  -d '{"customer_id":"smoke-obs","items":[{"sku":"SKU-0001","quantity":1}]}'
echo "  trace $trace_id"
all_apps=$(echo "$APPS" | tr ' ' '\n' | sort | tr '\n' ' ' | sed 's/ $//')
expect_eq "Tempo: the trace has spans from every service" "$all_apps" \
  "$(wait_for "$all_apps" tempo_services "$trace_id")"
expect_eq "Loki: every service logged lines with the trace ID" "$all_apps" \
  "$(wait_for "$all_apps" loki_services "$trace_id")"
expect_eq "Loki: trace_id is metadata, not an index label" "" \
  "$(curl -fsS "$LOKI/loki/api/v1/labels" | grep -o '"trace_id"' || true)"
# The latest exemplar on POST /orders: a trace ID attached to a histogram sample.
latest_exemplar() {
  curl -fsSG "$PROM/api/v1/query_exemplars" \
    --data-urlencode 'query=http_server_requests_seconds_bucket{job="order-service",uri="/orders"}' \
    --data-urlencode "start=$(($(date +%s) - 600))" --data-urlencode "end=$(date +%s)" |
    python3 -c "
import json, sys
exemplars = [e for s in json.load(sys.stdin)['data'] for e in s['exemplars']]
print(max(exemplars, key=lambda e: e['timestamp'])['labels']['trace_id'] if exemplars else '')"
}
# Exemplars are sampled (one per bucket, kept for a few seconds), so this order's
# own trace may not get one. What Grafana needs is that an exemplar leads to a
# trace Tempo has, so check that, waiting for the next scrape if there's none yet.
exemplar_trace=$(wait_for_any latest_exemplar)
expect_eq "Prometheus: the latest POST /orders exemplar leads to a trace in Tempo" "order-service" \
  "$(tempo_services "$exemplar_trace" | tr ' ' '\n' | grep -x order-service || true)"
# Docker checks health every 5 s: a service that traced it would show several
# traces here. Only since the current containers started, so traces from images
# built before a fix don't count. Tempo's start/end select whole blocks, not
# exact times, so each trace's own start time is compared here.
since=$(docker inspect -f '{{.State.StartedAt}}' "$(docker compose --profile core ps -q order-service)" |
  python3 -c "import sys; from datetime import datetime; print(int(datetime.fromisoformat(sys.stdin.read().strip()[:19] + '+00:00').timestamp()))")
health_traces=$(curl -fsSG "$TEMPO/api/search" --data-urlencode 'q={ name =~ "(?i).*(health|actuator|metrics).*" }' \
  --data-urlencode "start=$since" --data-urlencode "end=$(date +%s)" --data-urlencode "limit=500" |
  python3 -c "
import json, sys
since_ns = int(sys.argv[1]) * 10**9
print(sum(1 for t in json.load(sys.stdin).get('traces', []) if int(t['startTimeUnixNano']) >= since_ns))" "$since")
expect_eq "Tempo: no traces of health checks or scrapes since the services started" "0" "$health_traces"

echo "Grafana"
for uid in prometheus loki tempo; do
  expect_eq "datasource $uid is healthy" "OK" \
    "$(curl -fsS -u "admin:$GRAFANA_ADMIN_PASSWORD" "$GRAFANA/api/datasources/uid/$uid/health" |
      python3 -c "import json, sys; print(json.load(sys.stdin).get('status', ''))" 2>&1 || true)"
done
expect_eq "3 dashboards provisioned" "3" \
  "$(curl -fsS "$GRAFANA/api/search?tag=faultline" | python3 -c "import json, sys; print(len(json.load(sys.stdin)))")"
echo "  every dashboard query runs:"
status=0
python3 scripts/check_dashboards.py "$GRAFANA" || status=$?
report "all dashboard queries ran without error" "$status"

finish
