package dev.faultline.payment.provider;

import java.util.UUID;

/** Body of POST /charges on the payment provider. */
public record ChargeRequest(UUID orderId, long amountCents, String currency) {}
