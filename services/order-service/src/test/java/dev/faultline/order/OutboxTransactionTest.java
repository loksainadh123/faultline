package dev.faultline.order;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doThrow;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.support.IntegrationTest;
import dev.faultline.order.trace.TraceIds;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;

/** The core outbox guarantee: the order and its event are committed together or not at all. */
class OutboxTransactionTest extends IntegrationTest {

    @Autowired OrderService orderService;

    @Test
    void orderAndItsEventAreStoredTogether() {
        Order order = createOrder();

        assertThat(countOutboxRows(order.id())).isEqualTo(1);
        assertThat(isPublished(order.id())).isFalse();
    }

    @Test
    void failingOutboxWriteRollsBackTheOrder() {
        long ordersBefore = countOrders();
        doThrow(new IllegalStateException("simulated outbox failure"))
                .when(outboxRepository)
                .add(any(), any(), any(), any(), any());

        assertThatThrownBy(this::createOrder).hasMessage("simulated outbox failure");

        // The order INSERT ran before the outbox INSERT failed; the rollback must undo it.
        assertThat(countOrders()).isEqualTo(ordersBefore);
    }

    private Order createOrder() {
        return orderService.create(
                "customer-tx", List.of(new RequestedItem("SKU-0002", 1)), TraceIds.newTraceId());
    }

    private long countOrders() {
        return jdbc.sql("SELECT count(*) FROM orders").query(Long.class).single();
    }
}
