package dev.faultline.payment.events;

import com.fasterxml.jackson.annotation.JsonInclude;
import java.util.UUID;

/** Payload of PaymentFailed v1 (contracts/schemas/payment-failed.v1.schema.json). */
public record PaymentFailedPayload(
        UUID paymentId,
        UUID orderId,
        long amountCents,
        String currency,
        String reason,
        // Optional in the schema, where null is not a valid string: leave it out instead.
        @JsonInclude(JsonInclude.Include.NON_NULL) String detail) {

    public static final String EVENT_TYPE = "PaymentFailed";
    public static final String TOPIC = "payments.failed";
}
