package dev.faultline.order.api;

import dev.faultline.order.order.Order;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

public record OrderResponse(
        UUID orderId,
        String customerId,
        String status,
        long totalCents,
        String currency,
        String failureReason,
        Instant createdAt,
        Instant updatedAt,
        List<Item> items) {

    public record Item(String sku, int quantity, long unitPriceCents) {}

    public static OrderResponse from(Order order) {
        return new OrderResponse(
                order.id(),
                order.customerId(),
                order.status().name(),
                order.totalCents(),
                order.currency(),
                order.failureReason(),
                order.createdAt(),
                order.updatedAt(),
                order.lines().stream()
                        .map(l -> new Item(l.sku(), l.quantity(), l.unitPriceCents()))
                        .toList());
    }
}
