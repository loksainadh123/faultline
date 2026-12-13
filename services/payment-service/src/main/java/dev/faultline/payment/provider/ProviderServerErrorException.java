package dev.faultline.payment.provider;

/**
 * The provider answered 5xx. Our provider's contract is that a 5xx means "no charge was made for
 * this key" (a completed charge would be replayed instead), so after the retries are used up the
 * payment can safely be marked failed.
 */
public class ProviderServerErrorException extends RuntimeException {

    private final int status;

    public ProviderServerErrorException(int status) {
        super("payment provider answered HTTP " + status);
        this.status = status;
    }

    public int status() {
        return status;
    }
}
