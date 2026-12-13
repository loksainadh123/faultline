-- Applied at every start; every statement is idempotent.

-- One row per payment event. The primary key on event_id is the deduplication: a
-- redelivered event inserts nothing, so the customer is never notified twice.
CREATE TABLE IF NOT EXISTS notifications (
    event_id   UUID PRIMARY KEY,
    order_id   UUID NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('PAYMENT_SUCCEEDED', 'PAYMENT_FAILED')),
    message    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS notifications_order_idx ON notifications (order_id);
