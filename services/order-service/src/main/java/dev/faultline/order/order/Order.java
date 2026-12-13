package dev.faultline.order.order;

import java.time.Instant;
import java.util.List;
import java.util.UUID;

/** An order as stored. Money is in integer cents: floating point can't represent 0.10 exactly. */
public record Order(
        UUID id,
        String customerId,
        OrderStatus status,
        long totalCents,
        String currency,
        String failureReason,
        Instant createdAt,
        Instant updatedAt,
        List<Line> lines) {

    public record Line(int lineNo, String sku, int quantity, long unitPriceCents) {}
}
