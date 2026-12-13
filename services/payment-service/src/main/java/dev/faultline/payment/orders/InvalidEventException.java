package dev.faultline.payment.orders;

import dev.faultline.payment.errors.PermanentException;

/** The message is not a usable OrderCreated v1 event, so retrying it can never succeed. */
public class InvalidEventException extends PermanentException {

    public InvalidEventException(String message) {
        super(message);
    }

    public InvalidEventException(String message, Throwable cause) {
        super(message, cause);
    }
}
