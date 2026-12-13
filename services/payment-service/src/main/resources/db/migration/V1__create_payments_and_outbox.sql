-- One row per order, ever: the UNIQUE constraint on order_id is the final guard against
-- charging twice, even if Redis lost its idempotency keys.
CREATE TABLE payments (
    id                 UUID PRIMARY KEY,
    order_id           UUID NOT NULL UNIQUE,
    status             TEXT NOT NULL CHECK (status IN ('SUCCEEDED', 'FAILED')),
    amount_cents       BIGINT NOT NULL CHECK (amount_cents > 0),
    currency           CHAR(3) NOT NULL,
    provider_charge_id TEXT,
    failure_reason     TEXT,
    failure_detail     TEXT,
    created_at         TIMESTAMPTZ NOT NULL,
    CHECK ((status = 'SUCCEEDED') = (provider_charge_id IS NOT NULL))
);

-- Written (and committed) just before an HTTP request to the provider is sent. If it exists,
-- a charge may have happened even if we never saw the answer, so the payment must not be
-- marked FAILED; it is retried with the same idempotency key instead.
CREATE TABLE charge_attempts (
    order_id         UUID PRIMARY KEY,
    first_attempt_at TIMESTAMPTZ NOT NULL
);

-- Transactional outbox, same design as order-service (docs/adr/0003-transactional-outbox.md).
CREATE TABLE outbox (
    id           BIGSERIAL PRIMARY KEY,
    event_id     UUID NOT NULL UNIQUE,
    topic        TEXT NOT NULL,
    message_key  TEXT NOT NULL,
    payload      JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL,
    published_at TIMESTAMPTZ
);

CREATE INDEX outbox_unpublished_idx ON outbox (id) WHERE published_at IS NULL;
