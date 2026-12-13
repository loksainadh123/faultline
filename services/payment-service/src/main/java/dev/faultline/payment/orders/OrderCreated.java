package dev.faultline.payment.orders;

import java.util.List;
import java.util.UUID;

/**
 * What payment-service needs from an OrderCreated event. Unknown fields are ignored (tolerant
 * reader), so order-service can add fields without breaking us. The trace comes from the record's
 * traceparent header, not from the body's trace_id, so the body field isn't read.
 */
public record OrderCreated(
        UUID eventId, UUID orderId, long totalCents, String currency, List<Item> items) {

    public record Item(String sku, int quantity) {}
}
