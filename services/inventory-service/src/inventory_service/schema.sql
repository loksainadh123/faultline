-- Applied at every start; every statement is idempotent (IF NOT EXISTS, ON CONFLICT).

-- version is the optimistic lock: every change to a row increments it, so a writer can
-- tell whether the row changed since it read it.
CREATE TABLE IF NOT EXISTS stock (
    sku       TEXT PRIMARY KEY,
    available INT NOT NULL CHECK (available >= 0),
    version   BIGINT NOT NULL DEFAULT 0
);

-- One reservation per order. RESERVED holds stock; COMMITTED (payment succeeded) and
-- RELEASED (payment failed, stock returned) are final.
CREATE TABLE IF NOT EXISTS reservations (
    order_id   UUID PRIMARY KEY,
    status     TEXT NOT NULL CHECK (status IN ('RESERVED', 'COMMITTED', 'RELEASED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS reservation_items (
    order_id UUID NOT NULL REFERENCES reservations (order_id),
    sku      TEXT NOT NULL REFERENCES stock (sku),
    quantity INT NOT NULL CHECK (quantity BETWEEN 1 AND 100),
    PRIMARY KEY (order_id, sku)
);

-- Same SKUs as order-service's catalog. Each service owns its own copy of what it needs.
-- A million each: the load generator (about 8 units/s at 2 orders/s) would sell out
-- 1,000 in about 20 minutes, and an out-of-stock order never reaches the payment
-- provider, which would hide provider faults. A million lasts about two weeks of load.
INSERT INTO stock (sku, available) VALUES
    ('SKU-0001', 1000000), ('SKU-0002', 1000000), ('SKU-0003', 1000000),
    ('SKU-0004', 1000000), ('SKU-0005', 1000000), ('SKU-0006', 1000000),
    ('SKU-0007', 1000000), ('SKU-0008', 1000000), ('SKU-0009', 1000000),
    ('SKU-0010', 1000000)
ON CONFLICT (sku) DO NOTHING;
