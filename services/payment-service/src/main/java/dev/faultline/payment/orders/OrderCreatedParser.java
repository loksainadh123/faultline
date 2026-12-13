package dev.faultline.payment.orders;

import dev.faultline.payment.trace.TraceIds;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.regex.Pattern;
import org.springframework.stereotype.Component;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Turns the raw JSON of an orders.created message into an {@link OrderCreated}, or rejects it.
 *
 * <p>Only the fields payment-service uses are checked. That is enough to guarantee we never send a
 * nonsensical charge (a zero amount, a missing order ID) to the provider.
 */
@Component
public class OrderCreatedParser {

    private static final Pattern CURRENCY = Pattern.compile("^[A-Z]{3}$");

    private final JsonMapper json;

    public OrderCreatedParser(JsonMapper json) {
        this.json = json;
    }

    /**
     * @throws InvalidEventException if the value is not a usable OrderCreated v1 event
     */
    public OrderCreated parse(String value) {
        if (value == null) {
            throw new InvalidEventException("empty message");
        }
        JsonNode root;
        try {
            root = json.readTree(value);
        } catch (JacksonException e) {
            throw new InvalidEventException("not valid JSON", e);
        }
        String eventType = text(root, "event_type");
        if (!"OrderCreated".equals(eventType)) {
            throw new InvalidEventException("unexpected event_type: " + eventType);
        }
        if (root.path("schema_version").asInt(-1) != 1) {
            throw new InvalidEventException(
                    "unsupported schema_version: " + root.get("schema_version"));
        }
        JsonNode payload = root.path("payload");
        long totalCents = positiveLong(payload, "total_cents");
        String currency = text(payload, "currency");
        if (!CURRENCY.matcher(currency).matches()) {
            throw new InvalidEventException("invalid currency: " + currency);
        }
        // A missing or malformed trace ID must not lose the payment: start a new trace instead.
        String traceId = root.path("trace_id").asString(null);
        return new OrderCreated(
                uuid(root, "event_id"),
                TraceIds.isValid(traceId) ? traceId : TraceIds.newTraceId(),
                uuid(payload, "order_id"),
                totalCents,
                currency,
                items(payload.path("items")));
    }

    private static List<OrderCreated.Item> items(JsonNode node) {
        if (!node.isArray() || node.isEmpty()) {
            throw new InvalidEventException("items must be a non-empty array");
        }
        List<OrderCreated.Item> items = new ArrayList<>();
        for (JsonNode item : node) {
            long quantity = positiveLong(item, "quantity");
            if (quantity > 100) {
                throw new InvalidEventException("quantity out of range: " + quantity);
            }
            items.add(new OrderCreated.Item(text(item, "sku"), (int) quantity));
        }
        return List.copyOf(items);
    }

    private static String text(JsonNode node, String field) {
        JsonNode value = node.path(field);
        if (!value.isString() || value.asString().isBlank()) {
            throw new InvalidEventException("missing or empty field: " + field);
        }
        return value.asString();
    }

    private static long positiveLong(JsonNode node, String field) {
        JsonNode value = node.path(field);
        // canConvertToLong rejects numbers too big for a long instead of silently wrapping.
        if (!value.isIntegralNumber() || !value.canConvertToLong() || value.asLong() <= 0) {
            throw new InvalidEventException("missing or non-positive integer field: " + field);
        }
        return value.asLong();
    }

    private static UUID uuid(JsonNode node, String field) {
        String text = text(node, field);
        try {
            return UUID.fromString(text);
        } catch (IllegalArgumentException e) {
            throw new InvalidEventException("not a UUID in field " + field + ": " + text, e);
        }
    }
}
