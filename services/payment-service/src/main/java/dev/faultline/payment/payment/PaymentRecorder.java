package dev.faultline.payment.payment;

import dev.faultline.payment.events.EventEnvelope;
import dev.faultline.payment.events.PaymentFailedPayload;
import dev.faultline.payment.events.PaymentSucceededPayload;
import dev.faultline.payment.outbox.OutboxRepository;
import dev.faultline.payment.trace.CurrentTrace;
import java.util.UUID;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;
import tools.jackson.databind.json.JsonMapper;

/**
 * Writes the payment and its event in one transaction (transactional outbox, ADR 0003): either both
 * exist or neither does, so a recorded payment is always announced and vice versa.
 */
@Component
public class PaymentRecorder {

    static final int SCHEMA_VERSION = 1;

    private final PaymentRepository payments;
    private final OutboxRepository outbox;
    private final JsonMapper json;
    private final CurrentTrace currentTrace;

    public PaymentRecorder(
            PaymentRepository payments,
            OutboxRepository outbox,
            JsonMapper json,
            CurrentTrace currentTrace) {
        this.payments = payments;
        this.outbox = outbox;
        this.json = json;
        this.currentTrace = currentTrace;
    }

    /**
     * Returns false, and writes nothing, if the order already has a payment. The event joins the
     * current trace, and the outbox row stores it so the relay continues that trace.
     */
    @Transactional
    public boolean record(Payment payment) {
        if (!payments.insertIfAbsent(payment)) {
            return false;
        }
        EventEnvelope<?> event = toEvent(payment, currentTrace.traceId());
        String topic =
                payment.status() == PaymentStatus.SUCCEEDED
                        ? PaymentSucceededPayload.TOPIC
                        : PaymentFailedPayload.TOPIC;
        outbox.add(
                event.eventId(),
                topic,
                payment.orderId().toString(),
                json.writeValueAsString(event),
                currentTrace.propagationHeaders(),
                payment.createdAt());
        return true;
    }

    private static EventEnvelope<?> toEvent(Payment p, String traceId) {
        if (p.status() == PaymentStatus.SUCCEEDED) {
            return new EventEnvelope<>(
                    UUID.randomUUID(),
                    PaymentSucceededPayload.EVENT_TYPE,
                    p.createdAt(),
                    traceId,
                    SCHEMA_VERSION,
                    new PaymentSucceededPayload(
                            p.id(),
                            p.orderId(),
                            p.amountCents(),
                            p.currency(),
                            p.providerChargeId()));
        }
        return new EventEnvelope<>(
                UUID.randomUUID(),
                PaymentFailedPayload.EVENT_TYPE,
                p.createdAt(),
                traceId,
                SCHEMA_VERSION,
                new PaymentFailedPayload(
                        p.id(),
                        p.orderId(),
                        p.amountCents(),
                        p.currency(),
                        p.failureReason().name(),
                        p.failureDetail()));
    }
}
