package dev.faultline.order;

import static org.assertj.core.api.Assertions.assertThat;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.outbox.OutboxRelay;
import dev.faultline.order.support.Contracts;
import dev.faultline.order.support.IntegrationTest;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;

/** Producer side of the OrderCreated contract: what actually reaches Kafka matches the schema. */
class OrderCreatedContractTest extends IntegrationTest {

    private static final String SCHEMA = "order-created.v1.schema.json";

    @Autowired OrderService orderService;
    @Autowired OutboxRelay relay;

    @Test
    void publishedEventMatchesTheSchema() {
        Order order =
                orderService.create(
                        "customer-contract",
                        List.of(
                                new RequestedItem("SKU-0005", 3),
                                new RequestedItem("SKU-0009", 1)));
        for (int i = 0; i < 20 && !isPublished(order.id()); i++) {
            relay.relayPending();
        }

        String published =
                findRecord(
                                "orders.created",
                                r -> r.key().equals(order.id().toString()),
                                Duration.ofSeconds(15))
                        .orElseThrow()
                        .value();

        assertThat(Contracts.validate(SCHEMA, published)).isEmpty();
    }

    @Test
    void withOrderEventsV2TheEventNoLongerMatchesV1() throws Exception {
        setFlags("{\"order_events_v2\": true}");

        Order order = orderService.create("customer-v2", List.of(new RequestedItem("SKU-0001", 1)));

        String payload =
                jdbc.sql("SELECT payload::text FROM outbox WHERE message_key = :key")
                        .param("key", order.id().toString())
                        .query(String.class)
                        .single();
        assertThat(payload).contains("\"schema_version\": 2");
        assertThat(Contracts.validate(SCHEMA, payload)).isNotEmpty();
    }

    @Test
    void exampleMatchesTheSchema() {
        assertThat(Contracts.validate(SCHEMA, Contracts.example("order-created.v1.json")))
                .isEmpty();
    }

    @Test
    void schemaRejectsABrokenEvent() {
        // Guards the guard: if the validator silently accepted everything, the tests above
        // would pass for the wrong reason.
        String broken =
                Contracts.example("order-created.v1.json")
                        .replace("\"total_cents\": 5497", "\"total_cents\": 54.97")
                        .replace("\"trace_id\": \"4bf92f3577b34da6a3ce929d0e0e4736\",", "");

        assertThat(Contracts.validate(SCHEMA, broken)).hasSizeGreaterThanOrEqualTo(2);
    }
}
