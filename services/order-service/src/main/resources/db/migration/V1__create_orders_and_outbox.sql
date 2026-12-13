-- Product catalog: order-service owns prices, so clients send only SKU and quantity.
CREATE TABLE products (
    sku         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    price_cents BIGINT NOT NULL CHECK (price_cents > 0),
    currency    CHAR(3) NOT NULL
);

CREATE TABLE orders (
    id             UUID PRIMARY KEY,
    customer_id    TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('PENDING', 'PAID', 'FAILED')),
    total_cents    BIGINT NOT NULL CHECK (total_cents > 0),
    currency       CHAR(3) NOT NULL,
    failure_reason TEXT,
    created_at     TIMESTAMPTZ NOT NULL,
    updated_at     TIMESTAMPTZ NOT NULL
);

CREATE TABLE order_items (
    order_id         UUID NOT NULL REFERENCES orders (id),
    line_no          INT NOT NULL,
    sku              TEXT NOT NULL REFERENCES products (sku),
    quantity         INT NOT NULL CHECK (quantity BETWEEN 1 AND 100),
    unit_price_cents BIGINT NOT NULL CHECK (unit_price_cents > 0),
    PRIMARY KEY (order_id, line_no)
);

-- Transactional outbox: written in the same transaction as the order, then
-- published to Kafka by OutboxRelay. A NULL published_at means "not sent yet".
CREATE TABLE outbox (
    id           BIGSERIAL PRIMARY KEY,
    event_id     UUID NOT NULL UNIQUE,
    topic        TEXT NOT NULL,
    message_key  TEXT NOT NULL,
    payload      JSONB NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL,
    published_at TIMESTAMPTZ
);

-- Partial index: the relay only ever looks for unpublished rows, and this index
-- stays small however many published rows are kept.
CREATE INDEX outbox_unpublished_idx ON outbox (id) WHERE published_at IS NULL;
