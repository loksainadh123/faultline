package dev.faultline.payment.provider;

import java.util.function.Predicate;

/**
 * Makes the circuit breaker count a "409 still in progress" answer as a failure. Named in
 * application.yml ({@code record-result-predicate}).
 *
 * <p>The provider answers 409 only while an earlier attempt with the same idempotency key is still
 * running; with our read timeout, that means the earlier attempt got no answer in time. So against
 * a slow provider every order costs one timeout followed by 409s. Counted as healthy answers, they
 * kept the breaker's failure rate near 30%, below its 50% threshold, and the breaker never opened
 * while every charge took longer than the timeout (measured with the provider-slow-breaker fault
 * scenario). The provider is not broken when it says 409, but it is too slow, which is what the
 * breaker is for.
 */
public class InProgressIsAFailure implements Predicate<Object> {

    @Override
    public boolean test(Object result) {
        return result instanceof ChargeResponse.InProgress;
    }
}
