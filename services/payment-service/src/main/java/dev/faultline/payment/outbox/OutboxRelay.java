package dev.faultline.payment.outbox;

import dev.faultline.payment.outbox.OutboxRepository.PendingMessage;
import java.time.Clock;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Lazy;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Publishes outbox rows to Kafka, oldest first.
 *
 * <p>Delivery is at-least-once: if the process dies after Kafka acknowledged a message but before
 * published_at was committed, the message is sent again on the next poll. Consumers must be
 * idempotent; see contracts/README.md.
 */
@Component
@Lazy(false) // The dev profile makes beans lazy; nothing calls this bean, so it would never start.
@EnableConfigurationProperties(OutboxProperties.class)
public class OutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(OutboxRelay.class);

    private final OutboxRepository outbox;
    private final KafkaTemplate<String, String> kafka;
    private final TransactionTemplate transaction;
    private final OutboxProperties properties;
    private final Clock clock;

    public OutboxRelay(
            OutboxRepository outbox,
            KafkaTemplate<String, String> kafka,
            TransactionTemplate transaction,
            OutboxProperties properties,
            Clock clock) {
        this.outbox = outbox;
        this.kafka = kafka;
        this.transaction = transaction;
        this.properties = properties;
        this.clock = clock;
    }

    @Scheduled(
            fixedDelayString = "${outbox.relay.poll-interval}",
            initialDelayString = "${outbox.relay.initial-delay}")
    public void relayPending() {
        Integer published = transaction.execute(status -> publishBatch());
        if (published != null && published > 0) {
            log.debug("published {} outbox message(s)", published);
        }
    }

    /**
     * Runs inside one transaction so the row locks from lockPending are held until the published_at
     * updates commit. On the first failed send the batch stops: the rows already sent are committed
     * as published, the rest stay pending and keep their order.
     */
    private int publishBatch() {
        List<PendingMessage> batch = outbox.lockPending(properties.batchSize());
        int published = 0;
        for (PendingMessage message : batch) {
            try {
                // Waiting for the broker's acknowledgement (acks=all) before marking the row is
                // what makes "published" mean "durably in Kafka".
                kafka.send(message.topic(), message.key(), message.payload())
                        .get(properties.sendTimeout().toMillis(), TimeUnit.MILLISECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            } catch (ExecutionException | TimeoutException | RuntimeException e) {
                log.warn(
                        "outbox publish failed, will retry on next poll: outbox_id={} topic={}",
                        message.id(),
                        message.topic(),
                        e);
                break;
            }
            outbox.markPublished(message.id(), clock.instant());
            published++;
        }
        return published;
    }

    @Scheduled(fixedDelayString = "PT1H", initialDelayString = "PT1M")
    public void deleteOldPublished() {
        int deleted = outbox.deletePublishedBefore(clock.instant().minus(properties.retention()));
        if (deleted > 0) {
            log.info("deleted {} published outbox row(s)", deleted);
        }
    }
}
