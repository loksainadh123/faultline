package dev.faultline.order.payments;

import dev.faultline.order.order.OrderStatus;
import java.util.UUID;

/**
 * What order-service needs from a PaymentSucceeded or PaymentFailed event. Parsing only these
 * fields is the "tolerant reader" rule: new fields added by payment-service can't break us.
 */
public record PaymentOutcome(
        UUID eventId,
        String traceId,
        UUID orderId,
        OrderStatus finalStatus,
        String failureReason) {}
