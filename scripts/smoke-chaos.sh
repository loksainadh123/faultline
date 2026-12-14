#!/usr/bin/env bash
# Smoke test for chaos mode; run `make up-chaos` first.
# Checks that the fault injector's levers are really connected: each Toxiproxy
# proxy is in its service's path (cutting it makes that service not ready), every
# service re-reads its feature flags file without a restart, and a deploy in chaos
# mode keeps its route through Toxiproxy. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

TOXIPROXY=http://127.0.0.1:8474
TIMEOUT_S=${TIMEOUT_S:-60}
FLAGS_DIR=.chaos/flags
CHAOS="docker compose -f docker-compose.yml -f docker-compose.chaos.yml --profile core --profile chaos"
SAVED=$(mktemp -d)

set_proxy() { # set_proxy <name> <true|false>
  curl -fsS -o /dev/null -X POST -H 'Content-Type: application/json' \
    -d "{\"enabled\": $2}" "$TOXIPROXY/proxies/$1"
}
restore() {
  # Leave the stack as we found it, also when a check fails or on Ctrl-C.
  for proxy in orders-db inventory-db redis; do set_proxy "$proxy" true 2>/dev/null || true; done
  for svc in order-service payment-service inventory-service notification-service; do
    if [ -f "$SAVED/$svc.json" ]; then cp "$SAVED/$svc.json" "$FLAGS_DIR/$svc.json"
    else rm -f "$FLAGS_DIR/$svc.json"; fi
  done
  rm -rf "$SAVED"
}
trap restore EXIT

# Prints the seconds until <url> is ready (HTTP 200) or not ready (anything else,
# including no answer within 3 s, as Docker's healthcheck counts it), or "timeout".
wait_status() { # wait_status <url> <ready|not-ready>
  local start=$SECONDS code
  while [ $((SECONDS - start)) -lt "$TIMEOUT_S" ]; do
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$1" || true)
    if { [ "$2" = ready ] && [ "$code" = 200 ]; } || { [ "$2" = not-ready ] && [ "$code" != 200 ]; }; then
      echo "$((SECONDS - start))s"
      return
    fi
    sleep 1
  done
  echo timeout
}
container_env() { # container_env <service> <variable>
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$($CHAOS ps -q "$1")" |
    sed -n "s/^$2=//p"
}

echo "Toxiproxy"
id=$($CHAOS ps -q toxiproxy)
limit=$(docker inspect -f '{{.HostConfig.Memory}}' "$id" 2>/dev/null || echo 0)
expect_ok "toxiproxy has a mem_limit (${limit} bytes)" test "$limit" -gt 0
expect_eq "toxiproxy cannot swap" "$limit" "$(docker inspect -f '{{.HostConfig.MemorySwap}}' "$id" 2>/dev/null)"
expect_eq "toxiproxy publishes only its API, on 127.0.0.1" "127.0.0.1:8474" \
  "$(docker port "$id" | sed 's/.*-> //' | sort -u | tr '\n' ' ' | sed 's/ $//')"
expect_eq "three proxies, all enabled" "inventory-db=True orders-db=True redis=True" \
  "$(curl -fsS "$TOXIPROXY/proxies" | python3 -c "
import json, sys
print(' '.join(f'{n}={p[\"enabled\"]}' for n, p in sorted(json.load(sys.stdin).items())))" 2>&1 || true)"

echo "Routing"
expect_eq "order-service reaches Postgres through toxiproxy" \
  "jdbc:postgresql://toxiproxy:15432/orders" "$(container_env order-service SPRING_DATASOURCE_URL)"
expect_eq "inventory-service reaches Postgres through toxiproxy" "toxiproxy:15433" \
  "$(container_env inventory-service DB_HOST):$(container_env inventory-service DB_PORT)"
expect_eq "payment-service reaches Redis through toxiproxy" "toxiproxy:16379" \
  "$(container_env payment-service SPRING_DATA_REDIS_HOST):$(container_env payment-service SPRING_DATA_REDIS_PORT)"

# Each readiness check uses the dependency, so cutting the proxy must make the
# service not ready, and restoring it ready again. That proves the traffic really
# flows through the proxy, not just that the address points at it. Each service
# must be ready first, or "not ready" would prove nothing.
for pair in orders-db:8081 inventory-db:8083 redis:8082; do
  proxy=${pair%%:*} port=${pair#*:}
  waited=$(wait_status "http://127.0.0.1:$port/health/ready" ready)
  report ":$port is ready before cutting $proxy ($waited)" "$([ "$waited" != timeout ]; echo $?)"
  set_proxy "$proxy" false
  waited=$(wait_status "http://127.0.0.1:$port/health/ready" not-ready)
  report "cutting $proxy makes :$port not ready ($waited)" "$([ "$waited" != timeout ]; echo $?)"
  set_proxy "$proxy" true
  waited=$(wait_status "http://127.0.0.1:$port/health/ready" ready)
  report "restoring $proxy makes :$port ready again ($waited)" "$([ "$waited" != timeout ]; echo $?)"
done

echo "Feature flags at runtime"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
for svc in order-service payment-service inventory-service notification-service; do
  [ ! -f "$FLAGS_DIR/$svc.json" ] || cp "$FLAGS_DIR/$svc.json" "$SAVED/$svc.json"
  # Replaced by rename, like the fault injector does.
  printf '{"smoke_probe_a": true, "smoke_probe_b": 1, "smoke_probe_c": false}' >"$FLAGS_DIR/.$svc.tmp"
  mv "$FLAGS_DIR/.$svc.tmp" "$FLAGS_DIR/$svc.json"
done
for svc in order-service payment-service inventory-service notification-service; do
  start=$SECONDS seen=1
  while [ $((SECONDS - start)) -lt 15 ]; do
    if $CHAOS logs --since "$since" "$svc" 2>/dev/null | grep -q 'feature flags reloaded, 3 set'; then
      seen=0
      break
    fi
    sleep 1
  done
  report "$svc re-read its flags without a restart ($((SECONDS - start))s)" "$seen"
done

echo "Deploy in chaos mode"
status=0
./scripts/deploy.sh inventory-service "smoke-chaos-$(date +%s)" >/dev/null 2>&1 || status=$?
report "deploy.sh inventory-service" "$status"
expect_eq "the redeployed service still goes through toxiproxy" "toxiproxy:15433" \
  "$(container_env inventory-service DB_HOST):$(container_env inventory-service DB_PORT)"

finish
