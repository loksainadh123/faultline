package dev.faultline.payment.provider;

/** The answers from the provider that are not errors. */
public sealed interface ChargeResponse {

    /** HTTP 200: the customer was charged. */
    record Succeeded(String chargeId) implements ChargeResponse {}

    /** HTTP 402: the card was declined. A final business answer, not a failure of the provider. */
    record Declined(String declineCode) implements ChargeResponse {}

    /** HTTP 409: an earlier request with the same idempotency key is still running. */
    record InProgress() implements ChargeResponse {}
}
