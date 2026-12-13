package dev.faultline.payment.outbox;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("outbox.relay")
public record OutboxProperties(
        Duration pollInterval,
        Duration initialDelay,
        int batchSize,
        Duration sendTimeout,
        Duration retention) {}
