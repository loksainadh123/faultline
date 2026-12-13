package dev.faultline.order.payments;

import dev.faultline.order.order.OrderStatus;
import java.util.UUID;
import org.springframework.stereotype.Component;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/** Turns the raw JSON of a payment event into a {@link PaymentOutcome}. */
@Component
public class PaymentEventParser {

    private final JsonMapper json;

    public PaymentEventParser(JsonMapper json) {
        this.json = json;
    }

    /**
     * @throws tools.jackson.core.JacksonException if the value is not JSON
     * @throws IllegalArgumentException if a required field is missing or the event type is unknown
     */
    public PaymentOutcome parse(String value) {
        JsonNode root = json.readTree(value);
        String eventType = requiredText(root, "event_type");
        OrderStatus finalStatus =
                switch (eventType) {
                    case "PaymentSucceeded" -> OrderStatus.PAID;
                    case "PaymentFailed" -> OrderStatus.FAILED;
                    default ->
                            throw new IllegalArgumentException(
                                    "unexpected event_type: " + eventType);
                };
        JsonNode payload = root.path("payload");
        String reason = finalStatus == OrderStatus.FAILED ? requiredText(payload, "reason") : null;
        return new PaymentOutcome(
                UUID.fromString(requiredText(root, "event_id")),
                root.path("trace_id").asString(null),
                UUID.fromString(requiredText(payload, "order_id")),
                finalStatus,
                reason);
    }

    private static String requiredText(JsonNode node, String field) {
        JsonNode value = node.path(field);
        if (!value.isString() || value.asString().isBlank()) {
            throw new IllegalArgumentException("missing or empty field: " + field);
        }
        return value.asString();
    }
}
