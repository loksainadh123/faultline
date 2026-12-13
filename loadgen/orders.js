// Steady order traffic for the demo shop: a fixed number of new orders per second,
// whatever the response time (an "open" workload, like real users arriving).
//
// Run with `make load` (RATE orders/s for DURATION); the stack must be up.
import http from 'k6/http';
import { check } from 'k6';

const RATE = Number(__ENV.RATE || 2);
const DURATION = __ENV.DURATION || '1m';
const BASE_URL = __ENV.BASE_URL || 'http://order-service:8081';
// Same SKUs as order-service's catalog and inventory-service's stock.
const SKUS = Array.from({ length: 10 }, (_, i) => `SKU-${String(i + 1).padStart(4, '0')}`);

export const options = {
  scenarios: {
    orders: {
      // constant-arrival-rate starts iterations on schedule even if earlier ones are slow,
      // so a slow service shows up as latency and dropped iterations, not as less load.
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: DURATION,
      preAllocatedVUs: 4,
      maxVUs: 20,
    },
  },
  // Pass/fail criteria for the run, not performance claims.
  thresholds: {
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
  },
};

function randomItems() {
  const count = 1 + Math.floor(Math.random() * 3);
  const pool = SKUS.slice();
  const items = [];
  for (let i = 0; i < count; i++) {
    // Distinct SKUs: order-service rejects an order that lists a SKU twice.
    const [sku] = pool.splice(Math.floor(Math.random() * pool.length), 1);
    items.push({ sku, quantity: 1 + Math.floor(Math.random() * 3) });
  }
  return items;
}

export default function () {
  const body = JSON.stringify({ customer_id: `load-${__VU}`, items: randomItems() });
  const res = http.post(`${BASE_URL}/orders`, body, {
    headers: { 'Content-Type': 'application/json' },
    tags: { name: 'POST /orders' },
  });
  check(res, { 'order accepted (201)': (r) => r.status === 201 });
}
