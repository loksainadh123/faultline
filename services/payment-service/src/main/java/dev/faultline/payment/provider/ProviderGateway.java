package dev.faultline.payment.provider;

import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry;
import io.github.resilience4j.retry.Retry;
import io.github.resilience4j.retry.RetryRegistry;
import java.util.UUID;
import java.util.function.Supplier;
import org.springframework.stereotype.Component;

/**
 * Calls the provider through a retry and a circuit breaker, configured under {@code
 * resilience4j.*.instances.provider} in application.yml.
 *
 * <p>The retry wraps the circuit breaker, so every attempt is seen (and counted) by the breaker,
 * and an open breaker stops the retries at once ({@code CallNotPermittedException} is not retried).
 * Only 5xx answers and I/O errors count as failures: a declined card is a healthy provider giving a
 * business answer.
 *
 * <p>Retrying a charge is safe only because every attempt for an order carries the same idempotency
 * key: the provider replays the first result instead of charging again.
 */
@Component
public class ProviderGateway {

    private final ProviderClient client;
    private final CircuitBreaker circuitBreaker;
    private final Retry retry;

    public ProviderGateway(
            ProviderClient client, CircuitBreakerRegistry breakers, RetryRegistry retries) {
        this.client = client;
        this.circuitBreaker = breakers.circuitBreaker("provider");
        this.retry = retries.retry("provider");
    }

    /**
     * @param beforeEachSend runs right before every HTTP attempt, and only when the breaker lets
     *     the attempt through; used to record durably that a charge may have been made
     * @throws io.github.resilience4j.circuitbreaker.CallNotPermittedException if the breaker is
     *     open
     * @throws ProviderServerErrorException if the provider still answers 5xx after the retries
     * @throws org.springframework.web.client.ResourceAccessException if the provider still can't be
     *     reached, or doesn't answer in time, after the retries
     */
    public ChargeResponse charge(ChargeRequest request, Runnable beforeEachSend) {
        String key = idempotencyKey(request.orderId());
        Supplier<ChargeResponse> attempt =
                () -> {
                    beforeEachSend.run();
                    return client.charge(key, request);
                };
        return Retry.decorateSupplier(
                        retry, CircuitBreaker.decorateSupplier(circuitBreaker, attempt))
                .get();
    }

    /**
     * Derived from the order, never random: a redelivered event, or a restart in the middle of a
     * payment, must reuse the key of the first attempt.
     */
    static String idempotencyKey(UUID orderId) {
        return "order-" + orderId;
    }
}
