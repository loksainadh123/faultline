package dev.faultline.payment.errors;

/**
 * Processing failed in a way that retrying cannot fix (a malformed event, a request a dependency
 * rejects as invalid). The Kafka error handler dead-letters the message immediately, so it does not
 * block the partition.
 */
public class PermanentException extends RuntimeException {

    public PermanentException(String message) {
        super(message);
    }

    public PermanentException(String message, Throwable cause) {
        super(message, cause);
    }
}
