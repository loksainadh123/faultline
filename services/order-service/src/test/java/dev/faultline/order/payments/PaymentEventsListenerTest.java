package dev.faultline.order.payments;

import static dev.faultline.order.support.Eventually.assertEventually;
import static org.assertj.core.api.Assertions.assertThat;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.order.OrderStatus;
import dev.faultline.order.support.Contracts;
import dev.faultline.order.support.IntegrationTest;
import dev.faultline.order.trace.TraceIds;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;

/** End to end through the real broker: payment events drive the order's final status. */
class PaymentEventsListenerTest extends IntegrationTest {

    private static final Duration TIMEOUT = Duration.ofSeconds(20);

    @Autowired OrderService orderService;

    @Test
    void paymentSucceededMarksTheOrderPaid() throws Exception {
        Order order = createOrder();

        send("payments.succeeded", order.id(), succeededEvent(order.id()));

        assertEventually("order PAID", TIMEOUT, () -> statusOf(order.id()) == OrderStatus.PAID);
    }

    @Test
    void paymentFailedRecordsTheReason() throws Exception {
        Order order = createOrder();

        send("payments.failed", order.id(), failedEvent(order.id()));

        assertEventually("order FAILED", TIMEOUT, () -> statusOf(order.id()) == OrderStatus.FAILED);
        assertThat(orderService.find(order.id()).orElseThrow().failureReason())
                .isEqualTo("OUT_OF_STOCK");
    }

    @Test
    void aLateOrDuplicateEventDoesNotOverwriteTheFinalStatus() throws Exception {
        Order order = createOrder();
        Order marker = createOrder();
        send("payments.failed", order.id(), failedEvent(order.id()));
        assertEventually("order FAILED", TIMEOUT, () -> statusOf(order.id()) == OrderStatus.FAILED);

        // Same topic and same key (so same partition) as the late event, but about another
        // order: once the marker order is PAID, the late event before it was processed too.
        send("payments.succeeded", order.id(), succeededEvent(order.id()));
        send("payments.succeeded", order.id(), succeededEvent(marker.id()));
        assertEventually("marker PAID", TIMEOUT, () -> statusOf(marker.id()) == OrderStatus.PAID);

        assertThat(statusOf(order.id())).isEqualTo(OrderStatus.FAILED);
    }

    @Test
    void anUnreadableMessageIsSkippedAndDoesNotBlockThePartition() throws Exception {
        Order order = createOrder();

        send("payments.succeeded", order.id(), "this is not json");
        send("payments.succeeded", order.id(), succeededEvent(order.id()));

        assertEventually("order PAID", TIMEOUT, () -> statusOf(order.id()) == OrderStatus.PAID);
    }

    private Order createOrder() {
        return orderService.create(
                "customer-listener",
                List.of(new RequestedItem("SKU-0007", 1)),
                TraceIds.newTraceId());
    }

    private OrderStatus statusOf(UUID orderId) {
        return orderService.find(orderId).orElseThrow().status();
    }

    private void send(String topic, UUID key, String value) throws Exception {
        kafkaTemplate.send(topic, key.toString(), value).get();
    }

    /** The contract example, re-pointed at our order and given a fresh event_id. */
    private static String succeededEvent(UUID orderId) {
        return withIds(Contracts.example("payment-succeeded.v1.json"), orderId);
    }

    private static String failedEvent(UUID orderId) {
        return withIds(Contracts.example("payment-failed.v1.json"), orderId);
    }

    private static String withIds(String example, UUID orderId) {
        return example.replace("0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b", orderId.toString())
                .replaceFirst(
                        "\"event_id\": \"[0-9a-f-]+\"",
                        "\"event_id\": \"" + UUID.randomUUID() + "\"");
    }
}
