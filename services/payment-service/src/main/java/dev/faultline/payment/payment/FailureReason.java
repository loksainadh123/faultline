package dev.faultline.payment.payment;

/** The reason values of PaymentFailed v1 (contracts/schemas/payment-failed.v1.schema.json). */
public enum FailureReason {
    /** inventory-service could not reserve the items; the customer was not charged. */
    OUT_OF_STOCK,
    /** The provider declined the card. */
    CARD_DECLINED,
    /** The circuit breaker was open and no charge had ever been attempted for this order. */
    PROVIDER_UNAVAILABLE,
    /** The provider kept answering 5xx until the retries were used up. */
    PROVIDER_ERROR
}
