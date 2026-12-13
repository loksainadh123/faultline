package dev.faultline.payment.trace;

import java.util.HexFormat;
import java.util.concurrent.ThreadLocalRandom;
import java.util.regex.Pattern;

/**
 * W3C trace IDs (32 lowercase hex characters, not all zeros).
 *
 * <p>payment-service carries the trace ID of the OrderCreated event into its logs and its own
 * events, so one order can be followed across services. Phase 2 replaces this with OpenTelemetry.
 */
public final class TraceIds {

    /** MDC key: structured log lines include it automatically. */
    public static final String MDC_KEY = "trace_id";

    private static final Pattern VALID = Pattern.compile("^[0-9a-f]{32}$");
    private static final String ALL_ZEROS = "0".repeat(32);

    private TraceIds() {}

    public static String newTraceId() {
        // Not a secret, so a fast non-cryptographic random source is fine.
        byte[] bytes = new byte[16];
        String id;
        do {
            ThreadLocalRandom.current().nextBytes(bytes);
            id = HexFormat.of().formatHex(bytes);
        } while (id.equals(ALL_ZEROS));
        return id;
    }

    public static boolean isValid(String candidate) {
        return candidate != null
                && VALID.matcher(candidate).matches()
                && !candidate.equals(ALL_ZEROS);
    }
}
