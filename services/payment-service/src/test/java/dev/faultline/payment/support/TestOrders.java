package dev.faultline.payment.support;

import dev.faultline.payment.orders.OrderCreated;
import java.util.List;
import java.util.UUID;

/** OrderCreated test data, based on the contract example so tests use the real format. */
public final class TestOrders {

    public static final long TOTAL_CENTS = 5497;

    private static final String EXAMPLE_ORDER_ID = "0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b";
    private static final String EXAMPLE_EVENT_ID = "5f1c2a9e-8b7d-4c3e-9a1f-2b3c4d5e6f70";

    private TestOrders() {}

    /** The same order as the contract example, with a new order ID. */
    public static OrderCreated order(UUID orderId) {
        return new OrderCreated(
                UUID.randomUUID(),
                "4bf92f3577b34da6a3ce929d0e0e4736",
                orderId,
                TOTAL_CENTS,
                "USD",
                List.of(
                        new OrderCreated.Item("SKU-0001", 2),
                        new OrderCreated.Item("SKU-0003", 1)));
    }

    /** The contract example as JSON, with a new order ID and a new event ID. */
    public static String json(UUID orderId) {
        return Contracts.example("order-created.v1.json")
                .replace(EXAMPLE_ORDER_ID, orderId.toString())
                .replace(EXAMPLE_EVENT_ID, UUID.randomUUID().toString());
    }
}
