package dev.faultline.payment.errors;

/**
 * Processing failed for a reason that may go away (a dependency is down, another consumer holds the
 * order's lock, the provider's answer was lost). The Kafka error handler redelivers the message
 * with exponential backoff and dead-letters it only if the failure persists.
 */
public class TransientException extends RuntimeException {

    public TransientException(String message) {
        super(message);
    }

    public TransientException(String message, Throwable cause) {
        super(message, cause);
    }
}
