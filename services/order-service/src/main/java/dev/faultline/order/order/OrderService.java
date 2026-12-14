package dev.faultline.order.order;

import dev.faultline.order.events.EventEnvelope;
import dev.faultline.order.events.OrderCreatedPayload;
import dev.faultline.order.flags.FeatureFlags;
import dev.faultline.order.outbox.OutboxRepository;
import dev.faultline.order.trace.CurrentTrace;
import java.time.Clock;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import tools.jackson.databind.json.JsonMapper;

@Service
public class OrderService {

    public static final String ORDERS_CREATED_TOPIC = "orders.created";

    /** One requested line: the client chooses SKU and quantity, never the price. */
    public record RequestedItem(String sku, int quantity) {}

    private final OrderRepository orders;
    private final ProductCatalog catalog;
    private final OutboxRepository outbox;
    private final JsonMapper json;
    private final CurrentTrace currentTrace;
    private final FeatureFlags flags;
    private final Clock clock;

    public OrderService(
            OrderRepository orders,
            ProductCatalog catalog,
            OutboxRepository outbox,
            JsonMapper json,
            CurrentTrace currentTrace,
            FeatureFlags flags,
            Clock clock) {
        this.orders = orders;
        this.catalog = catalog;
        this.outbox = outbox;
        this.json = json;
        this.currentTrace = currentTrace;
        this.flags = flags;
        this.clock = clock;
    }

    /**
     * Stores the order and its OrderCreated event in one database transaction. Either both rows are
     * committed or neither is, so an order can never exist without its event (or the reverse).
     * Publishing to Kafka happens later, in OutboxRelay, so the outbox row also stores the current
     * trace context: the relay continues this trace when it publishes.
     */
    @Transactional
    public Order create(String customerId, List<RequestedItem> items) {
        Map<String, Product> products = catalog.findBySkus(distinctSkus(items));

        List<Order.Line> lines = new ArrayList<>();
        long totalCents = 0;
        String currency = null;
        for (RequestedItem item : items) {
            Product product = products.get(item.sku());
            if (product == null) {
                throw new InvalidOrderException("unknown SKU: " + item.sku());
            }
            if (currency != null && !currency.equals(product.currency())) {
                throw new InvalidOrderException("all items must use the same currency");
            }
            currency = product.currency();
            lines.add(
                    new Order.Line(
                            lines.size() + 1, item.sku(), item.quantity(), product.priceCents()));
            // Exact arithmetic: overflow throws instead of silently wrapping to a negative total.
            totalCents =
                    Math.addExact(
                            totalCents, Math.multiplyExact(product.priceCents(), item.quantity()));
        }

        // Postgres stores microseconds; truncating keeps the event and the row identical.
        Instant now = clock.instant().truncatedTo(ChronoUnit.MICROS);
        Order order =
                new Order(
                        UUID.randomUUID(),
                        customerId,
                        OrderStatus.PENDING,
                        totalCents,
                        currency,
                        null,
                        now,
                        now,
                        List.copyOf(lines));
        orders.insert(order);

        EventEnvelope<OrderCreatedPayload> event =
                new EventEnvelope<>(
                        UUID.randomUUID(),
                        OrderCreatedPayload.EVENT_TYPE,
                        now,
                        currentTrace.traceId(),
                        schemaVersion(),
                        OrderCreatedPayload.from(order));
        outbox.add(
                event.eventId(),
                ORDERS_CREATED_TOPIC,
                order.id().toString(),
                json.writeValueAsString(event),
                currentTrace.propagationHeaders(),
                now);
        return order;
    }

    /**
     * The {@code order_events_v2} flag announces events as schema version 2, which no consumer
     * supports yet: payment-service rejects each one as a poison message and dead-letters it. A
     * planted mistake for the fault injector's poison-messages scenario (chaos/scenarios), like a
     * producer upgraded before its consumers. Off everywhere else.
     */
    private int schemaVersion() {
        return flags.isOn("order_events_v2") ? 2 : OrderCreatedPayload.SCHEMA_VERSION;
    }

    @Transactional(readOnly = true)
    public Optional<Order> find(UUID id) {
        return orders.findById(id);
    }

    private static Set<String> distinctSkus(List<RequestedItem> items) {
        Set<String> skus = new HashSet<>();
        for (RequestedItem item : items) {
            if (!skus.add(item.sku())) {
                throw new InvalidOrderException(
                        "SKU appears more than once, combine the quantities: " + item.sku());
            }
        }
        return skus;
    }
}
