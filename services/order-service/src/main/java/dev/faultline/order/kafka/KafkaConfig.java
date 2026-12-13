package dev.faultline.order.kafka;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.kafka.core.ProducerFactory;
import org.springframework.kafka.listener.CommonErrorHandler;
import org.springframework.kafka.listener.DefaultErrorHandler;
import org.springframework.util.backoff.FixedBackOff;
import tools.jackson.core.JacksonException;

@Configuration(proxyBeanMethods = false)
public class KafkaConfig {

    private static final Logger log = LoggerFactory.getLogger(KafkaConfig.class);

    /**
     * Keys and values are strings: the outbox already holds the serialized JSON. Declared
     * explicitly because Spring Boot's default is a {@code KafkaTemplate<?, ?>}; the precise type
     * documents what we send and lets tests target this bean. Being our own bean, it doesn't get
     * Boot's {@code spring.kafka.template.observation-enabled}, so observation is switched on here:
     * each send gets a producer span and carries the trace in a {@code traceparent} header.
     */
    @Bean
    KafkaTemplate<String, String> kafkaTemplate(ProducerFactory<String, String> producerFactory) {
        KafkaTemplate<String, String> template = new KafkaTemplate<>(producerFactory);
        template.setObservationEnabled(true);
        return template;
    }

    /**
     * Transient failures (for example the database is briefly unavailable) are retried twice, one
     * second apart. A message that can never be parsed is not retried. After that the message is
     * logged with its coordinates and skipped, so one bad message can't block the partition. Unlike
     * payment-service, order-service has no dead-letter topic (see contracts/README.md).
     */
    @Bean
    CommonErrorHandler kafkaErrorHandler() {
        DefaultErrorHandler handler =
                new DefaultErrorHandler(
                        (record, exception) ->
                                log.error(
                                        "dropping message after failed processing: topic={}"
                                                + " partition={} offset={} key={}",
                                        record.topic(),
                                        record.partition(),
                                        record.offset(),
                                        record.key(),
                                        exception),
                        new FixedBackOff(1000L, 2L));
        handler.addNotRetryableExceptions(JacksonException.class, IllegalArgumentException.class);
        return handler;
    }
}
