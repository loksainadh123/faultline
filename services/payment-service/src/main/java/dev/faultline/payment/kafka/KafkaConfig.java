package dev.faultline.payment.kafka;

import dev.faultline.payment.errors.PermanentException;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.common.TopicPartition;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.NestedExceptionUtils;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.kafka.core.ProducerFactory;
import org.springframework.kafka.listener.CommonErrorHandler;
import org.springframework.kafka.listener.DeadLetterPublishingRecoverer;
import org.springframework.kafka.listener.DefaultErrorHandler;
import org.springframework.kafka.listener.RetryListener;
import org.springframework.util.backoff.ExponentialBackOff;

@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(RedeliveryProperties.class)
public class KafkaConfig {

    public static final String DEAD_LETTER_TOPIC = "payments.dlq";

    private static final Logger log = LoggerFactory.getLogger(KafkaConfig.class);

    /**
     * Keys and values are strings: the outbox already holds the serialized JSON. Declared
     * explicitly because Spring Boot's default is a {@code KafkaTemplate<?, ?>}. Being our own
     * bean, it doesn't get Boot's {@code spring.kafka.template.observation-enabled}, so observation
     * is switched on here: payment events and dead-lettered messages carry the trace in a {@code
     * traceparent} header.
     */
    @Bean
    KafkaTemplate<String, String> kafkaTemplate(ProducerFactory<String, String> producerFactory) {
        KafkaTemplate<String, String> template = new KafkaTemplate<>(producerFactory);
        template.setObservationEnabled(true);
        return template;
    }

    /**
     * What happens when the listener throws:
     *
     * <ul>
     *   <li>{@link PermanentException} (for example a malformed event): straight to the dead-letter
     *       topic, so one bad message can't block its partition.
     *   <li>Anything else: redelivered with exponential backoff; if it still fails after {@code
     *       max-elapsed}, dead-lettered. While it waits, later messages of the same partition wait
     *       too, which keeps the per-order event order intact.
     * </ul>
     *
     * <p>The dead-letter record keeps the original key and value; Spring adds headers with the
     * source topic, partition, offset and exception. If publishing to the dead-letter topic itself
     * fails, the message is not committed and is retried, so it is never silently lost.
     */
    @Bean
    CommonErrorHandler kafkaErrorHandler(
            KafkaTemplate<String, String> kafkaTemplate, RedeliveryProperties redelivery) {
        DeadLetterPublishingRecoverer deadLetters =
                new DeadLetterPublishingRecoverer(
                        kafkaTemplate,
                        // Partition -1: let the producer pick it from the key (the order ID).
                        (record, exception) -> new TopicPartition(DEAD_LETTER_TOPIC, -1));
        ExponentialBackOff backOff =
                new ExponentialBackOff(
                        redelivery.initialInterval().toMillis(), redelivery.multiplier());
        backOff.setMaxInterval(redelivery.maxInterval().toMillis());
        backOff.setMaxElapsedTime(redelivery.maxElapsed().toMillis());
        DefaultErrorHandler handler = new DefaultErrorHandler(deadLetters, backOff);
        handler.addNotRetryableExceptions(PermanentException.class);
        // Spring logs nothing per failed attempt, so a stuck payment would be invisible.
        handler.setRetryListeners(new LoggingRetryListener());
        return handler;
    }

    /** One WARN line per failed attempt and one ERROR line per dead-lettered message. */
    static final class LoggingRetryListener implements RetryListener {

        @Override
        public void failedDelivery(
                ConsumerRecord<?, ?> record, Exception exception, int deliveryAttempt) {
            log.warn(
                    "processing failed: topic={} partition={} offset={} key={} attempt={} error={}",
                    record.topic(),
                    record.partition(),
                    record.offset(),
                    record.key(),
                    deliveryAttempt,
                    describe(exception));
        }

        @Override
        public void recovered(ConsumerRecord<?, ?> record, Exception exception) {
            log.error(
                    "sent to {}: topic={} partition={} offset={} key={} error={}",
                    DEAD_LETTER_TOPIC,
                    record.topic(),
                    record.partition(),
                    record.offset(),
                    record.key(),
                    describe(exception),
                    exception);
        }

        /** Our exception's message plus its root cause, without Spring's listener wrapper. */
        private static String describe(Exception exception) {
            Throwable ours = exception.getCause() != null ? exception.getCause() : exception;
            Throwable root = NestedExceptionUtils.getMostSpecificCause(ours);
            return root == ours ? ours.toString() : ours + " (cause: " + root + ")";
        }
    }
}
