package dev.faultline.payment.support;

import java.time.Duration;
import java.util.function.BooleanSupplier;

/** Polls a condition, for effects that happen asynchronously (for example a Kafka listener). */
public final class Eventually {

    private Eventually() {}

    public static void assertEventually(String description, Duration timeout, BooleanSupplier check)
            throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        while (System.nanoTime() < deadline) {
            if (check.getAsBoolean()) {
                return;
            }
            Thread.sleep(100);
        }
        throw new AssertionError("timed out after " + timeout + " waiting for: " + description);
    }
}
