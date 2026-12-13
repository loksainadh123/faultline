package dev.faultline.payment.events;

import java.util.UUID;

/** Payload of PaymentSucceeded v1 (contracts/schemas/payment-succeeded.v1.schema.json). */
public record PaymentSucceededPayload(
        UUID paymentId, UUID orderId, long amountCents, String currency, String providerChargeId) {

    public static final String EVENT_TYPE = "PaymentSucceeded";
    public static final String TOPIC = "payments.succeeded";
}
