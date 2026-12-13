package dev.faultline.order.payments;

import dev.faultline.order.order.OrderRepository;
import java.time.Clock;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Lazy;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

/** Closes the loop: a payment result moves the order from PENDING to PAID or FAILED. */
@Component
@Lazy(false) // The dev profile makes beans lazy; nothing calls this bean, so it would never start.
public class PaymentEventsListener {

    private static final Logger log = LoggerFactory.getLogger(PaymentEventsListener.class);

    private final PaymentEventParser parser;
    private final OrderRepository orders;
    private final Clock clock;

    public PaymentEventsListener(PaymentEventParser parser, OrderRepository orders, Clock clock) {
        this.parser = parser;
        this.orders = orders;
        this.clock = clock;
    }

    @KafkaListener(topics = {"payments.succeeded", "payments.failed"})
    public void onPaymentEvent(ConsumerRecord<String, String> record) {
        // The trace context arrives in the record's traceparent header: Spring Kafka's listener
        // observation continues the payment's trace and puts its ID in the logging MDC.
        PaymentOutcome outcome = parser.parse(record.value());
        boolean changed =
                orders.completePending(
                        outcome.orderId(),
                        outcome.finalStatus(),
                        outcome.failureReason(),
                        clock.instant());
        if (changed) {
            log.info(
                    "order {} is now {} (event_id={})",
                    outcome.orderId(),
                    outcome.finalStatus(),
                    outcome.eventId());
        } else {
            // Expected for redelivered events; also covers unknown order IDs.
            log.info(
                    "order {} not pending, ignoring {} (event_id={})",
                    outcome.orderId(),
                    outcome.finalStatus(),
                    outcome.eventId());
        }
    }
}
