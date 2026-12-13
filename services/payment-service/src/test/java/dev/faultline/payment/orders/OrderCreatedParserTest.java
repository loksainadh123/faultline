package dev.faultline.payment.orders;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.faultline.payment.support.Contracts;
import dev.faultline.payment.trace.TraceIds;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import tools.jackson.databind.PropertyNamingStrategies;
import tools.jackson.databind.json.JsonMapper;

/** Consumer side of the OrderCreated contract, plus the rejection rules. No Spring needed. */
class OrderCreatedParserTest {

    private final OrderCreatedParser parser =
            new OrderCreatedParser(
                    JsonMapper.builder()
                            .propertyNamingStrategy(PropertyNamingStrategies.SNAKE_CASE)
                            .build());

    private final String example = Contracts.example("order-created.v1.json");

    @Test
    void parsesTheContractExample() {
        OrderCreated order = parser.parse(example);

        assertThat(order.eventId())
                .isEqualTo(UUID.fromString("5f1c2a9e-8b7d-4c3e-9a1f-2b3c4d5e6f70"));
        assertThat(order.orderId())
                .isEqualTo(UUID.fromString("0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b"));
        assertThat(order.traceId()).isEqualTo("4bf92f3577b34da6a3ce929d0e0e4736");
        assertThat(order.totalCents()).isEqualTo(5497);
        assertThat(order.currency()).isEqualTo("USD");
        assertThat(order.items())
                .containsExactly(
                        new OrderCreated.Item("SKU-0001", 2), new OrderCreated.Item("SKU-0003", 1));
    }

    @Test
    void ignoresUnknownFields() {
        String withExtra = example.replace("\"currency\"", "\"coupon\": \"X\", \"currency\"");

        assertThat(parser.parse(withExtra).currency()).isEqualTo("USD");
    }

    @Test
    void replacesAnInvalidTraceIdInsteadOfRejectingThePayment() {
        String badTrace = example.replace("4bf92f3577b34da6a3ce929d0e0e4736", "not-a-trace");

        String traceId = parser.parse(badTrace).traceId();

        assertThat(TraceIds.isValid(traceId)).isTrue();
    }

    @ParameterizedTest
    @ValueSource(
            strings = {
                "\"total_cents\": 5497|\"total_cents\": 0",
                "\"total_cents\": 5497|\"total_cents\": 54.97",
                "\"total_cents\": 5497|\"total_cents\": 99999999999999999999",
                "\"total_cents\": 5497|\"total_cents\": \"5497\"",
                "\"currency\": \"USD\"|\"currency\": \"usd\"",
                "\"order_id\": \"0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b\"|\"order_id\": \"42\"",
                "\"event_type\": \"OrderCreated\"|\"event_type\": \"OrderShipped\"",
                "\"schema_version\": 1|\"schema_version\": 2",
                "\"quantity\": 2|\"quantity\": 0",
                "\"quantity\": 2|\"quantity\": 101"
            })
    void rejectsAnEventThatCannotBePaid(String replacement) {
        String[] parts = replacement.split("\\|");
        assertThat(example).contains(parts[0]);
        String invalid = example.replace(parts[0], parts[1]);

        assertThatThrownBy(() -> parser.parse(invalid)).isInstanceOf(InvalidEventException.class);
    }

    @Test
    void rejectsAnEmptyItemList() {
        String noItems = example.replaceAll("(?s)\"items\": \\[.*]", "\"items\": []");

        assertThatThrownBy(() -> parser.parse(noItems)).isInstanceOf(InvalidEventException.class);
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "not json", "[]", "null", "{}"})
    void rejectsGarbage(String value) {
        assertThatThrownBy(() -> parser.parse(value)).isInstanceOf(InvalidEventException.class);
    }
}
