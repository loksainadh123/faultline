package dev.faultline.payment.payment;

import dev.faultline.payment.orders.OrderCreated;
import java.time.Instant;
import java.util.UUID;

/** The final result of paying one order; there is at most one per order. */
public record Payment(
        UUID id,
        UUID orderId,
        PaymentStatus status,
        long amountCents,
        String currency,
        String providerChargeId,
        FailureReason failureReason,
        String failureDetail,
        Instant createdAt) {

    /** Same limit as "detail" in the PaymentFailed schema. */
    static final int MAX_DETAIL_LENGTH = 256;

    static Payment succeeded(OrderCreated order, String providerChargeId, Instant at) {
        return new Payment(
                UUID.randomUUID(),
                order.orderId(),
                PaymentStatus.SUCCEEDED,
                order.totalCents(),
                order.currency(),
                providerChargeId,
                null,
                null,
                at);
    }

    static Payment failed(OrderCreated order, FailureReason reason, String detail, Instant at) {
        return new Payment(
                UUID.randomUUID(),
                order.orderId(),
                PaymentStatus.FAILED,
                order.totalCents(),
                order.currency(),
                null,
                reason,
                truncate(detail),
                at);
    }

    // The detail can come from the provider's answer, so its length is not under our control.
    private static String truncate(String detail) {
        return detail == null || detail.length() <= MAX_DETAIL_LENGTH
                ? detail
                : detail.substring(0, MAX_DETAIL_LENGTH);
    }
}
