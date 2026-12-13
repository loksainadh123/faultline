package dev.faultline.order.payments;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.faultline.order.order.OrderStatus;
import dev.faultline.order.support.Contracts;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.json.JsonMapper;

/** Consumer side of the payment contracts: order-service can read what payment-service sends. */
class PaymentEventParserTest {

    private final PaymentEventParser parser = new PaymentEventParser(JsonMapper.builder().build());

    @Test
    void readsThePaymentSucceededExample() {
        String example = Contracts.example("payment-succeeded.v1.json");
        assertThat(Contracts.validate("payment-succeeded.v1.schema.json", example)).isEmpty();

        PaymentOutcome outcome = parser.parse(example);

        assertThat(outcome.orderId())
                .isEqualTo(UUID.fromString("0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b"));
        assertThat(outcome.finalStatus()).isEqualTo(OrderStatus.PAID);
        assertThat(outcome.failureReason()).isNull();
        assertThat(outcome.traceId()).isEqualTo("4bf92f3577b34da6a3ce929d0e0e4736");
    }

    @Test
    void readsThePaymentFailedExample() {
        String example = Contracts.example("payment-failed.v1.json");
        assertThat(Contracts.validate("payment-failed.v1.schema.json", example)).isEmpty();

        PaymentOutcome outcome = parser.parse(example);

        assertThat(outcome.finalStatus()).isEqualTo(OrderStatus.FAILED);
        assertThat(outcome.failureReason()).isEqualTo("OUT_OF_STOCK");
    }

    @Test
    void ignoresFieldsItDoesNotKnow() {
        String withExtraField =
                Contracts.example("payment-succeeded.v1.json")
                        .replace("\"payload\": {", "\"payload\": {\"new_field\": 1,");

        assertThat(parser.parse(withExtraField).finalStatus()).isEqualTo(OrderStatus.PAID);
    }

    @Test
    void rejectsNonJson() {
        assertThatThrownBy(() -> parser.parse("not json")).isInstanceOf(JacksonException.class);
    }

    @Test
    void rejectsAnEventWithoutOrderId() {
        String noOrderId =
                Contracts.example("payment-succeeded.v1.json")
                        .replace("\"order_id\": \"0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b\",", "");

        assertThatThrownBy(() -> parser.parse(noOrderId))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("order_id");
    }

    @Test
    void rejectsAnUnknownEventType() {
        String other =
                Contracts.example("payment-succeeded.v1.json")
                        .replace("\"PaymentSucceeded\"", "\"PaymentRefunded\"");

        assertThatThrownBy(() -> parser.parse(other))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("PaymentRefunded");
    }
}
