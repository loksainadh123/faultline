package dev.faultline.payment.payment;

import dev.faultline.payment.orders.OrderCreated;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * A receipt line for each payment, in the format behind the {@code new_receipt_format} flag.
 *
 * <p>Deliberately broken, for the fault injector's bad-deploy-npe scenario (chaos/scenarios): the
 * template table was shipped empty, so the lookup returns null and formatting throws a
 * NullPointerException for every order. The flag is off everywhere except in that scenario, which
 * turns it on through a deploy, so the deploy log shows the change.
 *
 * <p>Nothing here is named after faults on purpose: this class appears in stack traces, which the
 * incident agent reads, and a name like "InjectedBug" would hand it the answer.
 */
@Component
public class Receipts {

    /** Receipt templates by currency. Empty: the planted bug. */
    private static final Map<String, String> TEMPLATES = Map.of();

    String line(OrderCreated order) {
        String template = TEMPLATES.get(order.currency());
        return template.formatted(order.orderId(), order.totalCents());
    }
}
