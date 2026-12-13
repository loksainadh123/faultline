package dev.faultline.order.events;

import dev.faultline.order.order.Order;
import java.util.List;
import java.util.UUID;

/** Payload of OrderCreated v1 (contracts/schemas/order-created.v1.schema.json). */
public record OrderCreatedPayload(
        UUID orderId, String customerId, String currency, long totalCents, List<Item> items) {

    public static final String EVENT_TYPE = "OrderCreated";
    public static final int SCHEMA_VERSION = 1;

    public record Item(String sku, int quantity, long unitPriceCents) {}

    public static OrderCreatedPayload from(Order order) {
        return new OrderCreatedPayload(
                order.id(),
                order.customerId(),
                order.currency(),
                order.totalCents(),
                order.lines().stream()
                        .map(l -> new Item(l.sku(), l.quantity(), l.unitPriceCents()))
                        .toList());
    }
}
