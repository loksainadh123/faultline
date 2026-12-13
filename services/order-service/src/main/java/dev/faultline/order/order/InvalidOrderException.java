package dev.faultline.order.order;

/** The request is well-formed but can't become an order (unknown SKU, duplicate line, ...). */
public class InvalidOrderException extends RuntimeException {

    public InvalidOrderException(String message) {
        super(message);
    }
}
