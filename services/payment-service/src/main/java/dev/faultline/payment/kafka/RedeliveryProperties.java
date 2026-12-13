package dev.faultline.payment.kafka;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

/** Exponential backoff for transient failures, before a message goes to the dead-letter topic. */
@ConfigurationProperties("payments.redelivery")
public record RedeliveryProperties(
        Duration initialInterval, double multiplier, Duration maxInterval, Duration maxElapsed) {}
