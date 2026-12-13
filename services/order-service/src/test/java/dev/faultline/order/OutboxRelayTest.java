package dev.faultline.order;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.reset;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.outbox.OutboxRelay;
import dev.faultline.order.support.IntegrationTest;
import dev.faultline.order.trace.TraceIds;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.kafka.KafkaException;

class OutboxRelayTest extends IntegrationTest {

    @Autowired OrderService orderService;
    @Autowired OutboxRelay relay;

    @Test
    void publishesThePendingEventKeyedByOrderId() {
        Order order = createOrder();

        relayUntilPublished(order);

        ConsumerRecord<String, String> record =
                findRecord(
                                "orders.created",
                                r -> r.key().equals(order.id().toString()),
                                Duration.ofSeconds(15))
                        .orElseThrow();
        assertThat(record.value()).contains(order.id().toString()).contains("\"OrderCreated\"");
    }

    @Test
    void keepsTheEventPendingWhileKafkaIsDownAndPublishesItLater() {
        Order order = createOrder();
        doReturn(CompletableFuture.failedFuture(new KafkaException("simulated broker outage")))
                .when(kafkaTemplate)
                .send(anyString(), anyString(), anyString());

        relay.relayPending();
        assertThat(isPublished(order.id())).as("published while Kafka was down").isFalse();

        reset(kafkaTemplate); // "Kafka is back": the spy uses the real template again.
        relayUntilPublished(order);

        assertThat(
                        findRecord(
                                "orders.created",
                                r -> r.key().equals(order.id().toString()),
                                Duration.ofSeconds(15)))
                .isPresent();
    }

    private Order createOrder() {
        return orderService.create(
                "customer-relay", List.of(new RequestedItem("SKU-0004", 1)), TraceIds.newTraceId());
    }

    /** Containers are reused between runs, so older pending rows may be ahead in the queue. */
    private void relayUntilPublished(Order order) {
        for (int attempt = 0; attempt < 20 && !isPublished(order.id()); attempt++) {
            relay.relayPending();
        }
        assertThat(isPublished(order.id())).as("published after relaying").isTrue();
    }
}
