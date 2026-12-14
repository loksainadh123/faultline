package dev.faultline.payment.payment;

import dev.faultline.payment.errors.TransientException;
import dev.faultline.payment.flags.FeatureFlags;
import dev.faultline.payment.inventory.InventoryClient;
import dev.faultline.payment.orders.OrderCreated;
import dev.faultline.payment.provider.ChargeRequest;
import dev.faultline.payment.provider.ChargeResponse;
import dev.faultline.payment.provider.ProviderGateway;
import dev.faultline.payment.provider.ProviderServerErrorException;
import dev.faultline.payment.redis.OrderLock;
import io.github.resilience4j.circuitbreaker.CallNotPermittedException;
import java.time.Clock;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.client.ResourceAccessException;

/**
 * Pays one order: lock it, skip it if already paid, reserve stock, charge, record the result.
 *
 * <p>Every step is safe to repeat, because Kafka delivers at least once: the lock and the payment
 * lookup skip duplicates, the reservation is idempotent per order, and the charge carries an
 * idempotency key derived from the order.
 *
 * <p>A payment is only marked FAILED when we know the customer was not charged. When the outcome of
 * a charge is unknown (a timeout), a {@link TransientException} makes Kafka redeliver the event,
 * and the next attempt asks the provider again with the same key.
 */
@Service
public class PaymentProcessor {

    private static final Logger log = LoggerFactory.getLogger(PaymentProcessor.class);

    private final OrderLock lock;
    private final PaymentRepository payments;
    private final InventoryClient inventory;
    private final ProviderGateway provider;
    private final PaymentRecorder recorder;
    private final FeatureFlags flags;
    private final Receipts receipts;
    private final Clock clock;

    public PaymentProcessor(
            OrderLock lock,
            PaymentRepository payments,
            InventoryClient inventory,
            ProviderGateway provider,
            PaymentRecorder recorder,
            FeatureFlags flags,
            Receipts receipts,
            Clock clock) {
        this.lock = lock;
        this.payments = payments;
        this.inventory = inventory;
        this.provider = provider;
        this.recorder = recorder;
        this.flags = flags;
        this.receipts = receipts;
        this.clock = clock;
    }

    public void process(OrderCreated order) {
        try (OrderLock.Held held = lock.acquire(order.orderId())) {
            if (payments.exists(order.orderId())) {
                log.info(
                        "order {} already has a payment, skipping duplicate event {}",
                        order.orderId(),
                        order.eventId());
                return;
            }
            if (flags.isOn("new_receipt_format")) {
                log.info("receipt: {}", receipts.line(order)); // throws: see Receipts
            }
            if (inventory.reserve(order) == InventoryClient.Reservation.OUT_OF_STOCK) {
                fail(order, FailureReason.OUT_OF_STOCK, null);
                return;
            }
            charge(order);
        }
    }

    private void charge(OrderCreated order) {
        ChargeRequest request =
                new ChargeRequest(order.orderId(), order.totalCents(), order.currency());
        ChargeResponse response;
        try {
            response =
                    provider.charge(
                            request,
                            () -> payments.markChargeSent(order.orderId(), clock.instant()));
        } catch (CallNotPermittedException e) {
            if (payments.wasChargeSent(order.orderId())) {
                // An earlier attempt may have charged the customer; failing now could lose that.
                throw new TransientException(
                        "circuit open and an earlier charge attempt has an unknown outcome", e);
            }
            fail(order, FailureReason.PROVIDER_UNAVAILABLE, "circuit breaker open");
            return;
        } catch (ProviderServerErrorException e) {
            fail(order, FailureReason.PROVIDER_ERROR, e.getMessage());
            return;
        } catch (ResourceAccessException e) {
            throw new TransientException("no answer from the payment provider, outcome unknown", e);
        }
        switch (response) {
            case ChargeResponse.Succeeded s -> succeed(order, s.chargeId());
            case ChargeResponse.Declined d ->
                    fail(order, FailureReason.CARD_DECLINED, d.declineCode());
            case ChargeResponse.InProgress p ->
                    throw new TransientException("provider is still processing an earlier attempt");
        }
    }

    private void succeed(OrderCreated order, String chargeId) {
        save(Payment.succeeded(order, chargeId, clock.instant()), order);
    }

    private void fail(OrderCreated order, FailureReason reason, String detail) {
        save(Payment.failed(order, reason, detail, clock.instant()), order);
    }

    private void save(Payment payment, OrderCreated order) {
        if (recorder.record(payment)) {
            log.info(
                    "payment for order {} {}{}",
                    order.orderId(),
                    payment.status(),
                    payment.failureReason() == null ? "" : " (" + payment.failureReason() + ")");
        } else {
            log.warn("order {} got a payment concurrently, discarding ours", order.orderId());
        }
    }
}
