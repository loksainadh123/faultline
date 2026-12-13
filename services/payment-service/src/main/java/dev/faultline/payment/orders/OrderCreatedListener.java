package dev.faultline.payment.orders;

import dev.faultline.payment.payment.PaymentProcessor;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.springframework.context.annotation.Lazy;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

/**
 * Entry point of a payment. Exceptions thrown here are handled by the error handler in {@link
 * dev.faultline.payment.kafka.KafkaConfig}: retried with backoff, or dead-lettered.
 */
@Component
@Lazy(false) // The dev profile makes beans lazy; nothing calls this bean, so it would never start.
public class OrderCreatedListener {

    private final OrderCreatedParser parser;
    private final PaymentProcessor processor;

    public OrderCreatedListener(OrderCreatedParser parser, PaymentProcessor processor) {
        this.parser = parser;
        this.processor = processor;
    }

    @KafkaListener(topics = "orders.created")
    public void onOrderCreated(ConsumerRecord<String, String> record) {
        // Spring Kafka's listener observation has already continued the order's trace from the
        // record's traceparent header, so logs, HTTP calls and the payment event all join it.
        processor.process(parser.parse(record.value()));
    }
}
