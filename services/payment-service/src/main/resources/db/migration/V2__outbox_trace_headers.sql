-- The relay publishes outbox rows later, on another thread, so it can't see the
-- trace of the request that wrote them. Storing the propagation headers
-- (W3C traceparent, tracestate) lets it continue that trace. Rows written
-- before this migration get '{}' and are published as new traces.
ALTER TABLE outbox ADD COLUMN trace_headers JSONB NOT NULL DEFAULT '{}'::jsonb;
