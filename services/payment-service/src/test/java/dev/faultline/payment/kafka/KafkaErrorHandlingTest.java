package dev.faultline.payment.kafka;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.exactly;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED;
import static dev.faultline.payment.support.Eventually.assertEventually;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;

import com.github.tomakehurst.wiremock.matching.RequestPatternBuilder;
import dev.faultline.payment.support.IntegrationTest;
import dev.faultline.payment.support.TestOrders;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.UUID;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.common.header.Header;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.kafka.core.KafkaTemplate;

/** The whole path through Kafka: listener, error handler, redelivery and dead-letter topic. */
class KafkaErrorHandlingTest extends IntegrationTest {

    private static final Duration TIMEOUT = Duration.ofSeconds(20);

    @Autowired KafkaTemplate<String, String> kafka;

    @Test
    void anOrderCreatedEventIsPaid() throws Exception {
        UUID orderId = UUID.randomUUID();

        publish(orderId.toString(), TestOrders.json(orderId));

        assertEventually("payment recorded", TIMEOUT, () -> payment(orderId).isPresent());
        assertThat(payment(orderId).orElseThrow().get("status")).isEqualTo("SUCCEEDED");
    }

    @Test
    void aDuplicateDeliveryChargesOnlyOnce() throws Exception {
        UUID orderId = UUID.randomUUID();
        UUID marker = UUID.randomUUID();

        // Same partition, so the marker is processed after both copies.
        publishToPartition0(orderId.toString(), TestOrders.json(orderId));
        publishToPartition0(orderId.toString(), TestOrders.json(orderId));
        publishToPartition0(marker.toString(), TestOrders.json(marker));

        assertEventually("marker processed", TIMEOUT, () -> payment(marker).isPresent());
        assertThat(countPayments(orderId)).isEqualTo(1);
        WIREMOCK.verify(exactly(1), chargesFor(orderId));
    }

    @Test
    void anUnreadableMessageGoesToTheDeadLetterTopicAndProcessingContinues() throws Exception {
        String key = UUID.randomUUID().toString();
        UUID next = UUID.randomUUID();

        publishToPartition0(key, "this is not json");
        publishToPartition0(next.toString(), TestOrders.json(next));

        ConsumerRecord<String, String> dead =
                findRecord("payments.dlq", r -> key.equals(r.key()), TIMEOUT).orElseThrow();
        assertThat(dead.value()).isEqualTo("this is not json");
        assertThat(header(dead, "kafka_dlt-original-topic")).isEqualTo("orders.created");
        assertThat(header(dead, "kafka_dlt-exception-message")).contains("not valid JSON");
        // The bad message did not block the partition.
        assertEventually("next order paid", TIMEOUT, () -> payment(next).isPresent());
    }

    @Test
    void anInvalidEventIsDeadLetteredWithoutRetries() throws Exception {
        UUID orderId = UUID.randomUUID();
        String withoutItems = TestOrders.json(orderId).replaceFirst("\"items\"", "\"no_items\"");

        publish(orderId.toString(), withoutItems);

        assertThat(findRecord("payments.dlq", r -> orderId.toString().equals(r.key()), TIMEOUT))
                .isPresent();
        // Parsed once: a permanent failure skips the redelivery backoff entirely.
        verify(parser, times(1)).parse(withoutItems);
        WIREMOCK.verify(exactly(0), reservationsFor(orderId));
    }

    @Test
    void aTransientFailureIsRedeliveredUntilItSucceeds() throws Exception {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(
                post("/reservations")
                        .inScenario("inventory-restart")
                        .whenScenarioStateIs(STARTED)
                        .willReturn(aResponse().withStatus(503))
                        .willSetStateTo("up"));
        WIREMOCK.stubFor(
                post("/reservations")
                        .inScenario("inventory-restart")
                        .whenScenarioStateIs("up")
                        .willReturn(aResponse().withStatus(201)));

        publish(orderId.toString(), TestOrders.json(orderId));

        assertEventually("payment recorded", TIMEOUT, () -> payment(orderId).isPresent());
        assertThat(payment(orderId).orElseThrow().get("status")).isEqualTo("SUCCEEDED");
        WIREMOCK.verify(exactly(2), reservationsFor(orderId));
    }

    @Test
    void aPersistentTransientFailureEndsInTheDeadLetterTopic() throws Exception {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(503)));

        publish(orderId.toString(), TestOrders.json(orderId));

        ConsumerRecord<String, String> dead =
                findRecord("payments.dlq", r -> orderId.toString().equals(r.key()), TIMEOUT)
                        .orElseThrow();
        assertThat(header(dead, "kafka_dlt-exception-message")).contains("HTTP 503");
        assertThat(payment(orderId)).isEmpty();
        // Retried with backoff before giving up (max-elapsed is 1 s in tests).
        assertThat(WIREMOCK.countRequestsMatching(reservationsFor(orderId).build()).getCount())
                .isGreaterThan(2);
    }

    private void publish(String key, String value) throws Exception {
        kafka.send("orders.created", key, value).get();
    }

    private void publishToPartition0(String key, String value) throws Exception {
        kafka.send("orders.created", 0, key, value).get();
    }

    private static String header(ConsumerRecord<String, String> record, String name) {
        Header header = record.headers().lastHeader(name);
        return header == null ? null : new String(header.value(), StandardCharsets.UTF_8);
    }

    private static RequestPatternBuilder chargesFor(UUID orderId) {
        return postRequestedFor(urlEqualTo("/charges"))
                .withRequestBody(matchingJsonPath("$.order_id", equalTo(orderId.toString())));
    }

    private static RequestPatternBuilder reservationsFor(UUID orderId) {
        return postRequestedFor(urlEqualTo("/reservations"))
                .withRequestBody(matchingJsonPath("$.order_id", equalTo(orderId.toString())));
    }
}
