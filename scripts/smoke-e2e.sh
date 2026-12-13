#!/usr/bin/env bash
# End-to-end check of the demo shop; run `make up-core` first.
# Places one order and follows it through every service: payment, stock,
# notification. Then checks that no recent order is stuck in PENDING, which
# catches lost events after `make load`. Compatible with macOS's bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

set -a
# shellcheck source=/dev/null
source .env
set +a

# shellcheck source=scripts/lib.sh
source scripts/lib.sh

TIMEOUT_S=${TIMEOUT_S:-60}

orders_db() { psql_as orders_svc "$ORDERS_DB_PASSWORD" orders "$1"; }
payments_db() { psql_as payments_svc "$PAYMENTS_DB_PASSWORD" payments "$1"; }
inventory_db() { psql_as inventory_svc "$INVENTORY_DB_PASSWORD" inventory "$1"; }
notifications_db() { psql_as notifications_svc "$NOTIFICATIONS_DB_PASSWORD" notifications "$1"; }
json_field() { python3 -c "import json, sys; print(json.load(sys.stdin)[sys.argv[1]] or '')" "$1"; }

echo "One order, end to end"
order_id=$(curl -fsS -X POST http://127.0.0.1:8081/orders \
  -H 'Content-Type: application/json' \
  -d '{"customer_id":"smoke-e2e","items":[{"sku":"SKU-0001","quantity":1},{"sku":"SKU-0002","quantity":2}]}' |
  json_field order_id)
echo "  order $order_id"

status=PENDING
deadline=$((SECONDS + TIMEOUT_S))
while [ "$status" = PENDING ] && [ "$SECONDS" -lt "$deadline" ]; do
  sleep 1
  status=$(curl -fsS "http://127.0.0.1:8081/orders/$order_id" | json_field status)
done
expect_ok "order reached a final state within ${TIMEOUT_S}s" test "$status" != PENDING
reason=$(curl -fsS "http://127.0.0.1:8081/orders/$order_id" | json_field failure_reason)

# The expected state of every service follows from how the order ended.
case "$status:$reason" in
  PAID:) payment=SUCCEEDED; reservation=COMMITTED ;;
  FAILED:OUT_OF_STOCK) payment=FAILED; reservation="" ;;
  FAILED:*) payment=FAILED; reservation=RELEASED ;;
  *) payment="?"; reservation="?" ;;
esac
echo "  ended as $status ${reason:-}"
expect_eq "payment-service recorded $payment" "$payment" \
  "$(payments_db "SELECT status FROM payments WHERE order_id = '$order_id'" 2>&1 || true)"
# The payment event reaches inventory and notification asynchronously; give them a moment.
sleep 2
expect_eq "inventory-service reservation is ${reservation:-absent}" "$reservation" \
  "$(inventory_db "SELECT status FROM reservations WHERE order_id = '$order_id'" 2>&1 || true)"
expect_eq "notification-service recorded exactly one notification" "1" \
  "$(notifications_db "SELECT count(*) FROM notifications WHERE order_id = '$order_id'" 2>&1 || true)"

echo "Recent orders"
# Orders from the last 10 minutes, except the newest 30 s which may still be in flight.
expect_eq "no order stuck in PENDING" "0" \
  "$(orders_db "SELECT count(*) FROM orders WHERE status = 'PENDING'
                AND created_at BETWEEN now() - interval '10 minutes' AND now() - interval '30 seconds'" 2>&1 || true)"
echo "  last 10 minutes: $(orders_db "SELECT string_agg(status || ' ' || n, ', ' ORDER BY status)
  FROM (SELECT status, count(*) AS n FROM orders
        WHERE created_at > now() - interval '10 minutes' GROUP BY status) s" 2>&1 || true)"

finish
