package dev.faultline.payment;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static dev.faultline.payment.support.Eventually.assertEventually;
import static org.assertj.core.api.Assertions.assertThat;

import dev.faultline.payment.outbox.OutboxRelay;
import dev.faultline.payment.payment.PaymentProcessor;
import dev.faultline.payment.support.Contracts;
import dev.faultline.payment.support.IntegrationTest;
import dev.faultline.payment.support.TestOrders;
import java.time.Duration;
import java.util.UUID;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import tools.jackson.databind.json.JsonMapper;

/**
 * Producer side of the payment contracts: the events payment-service really puts on Kafka must
 * match contracts/schemas. Consumers test against the examples, so both sides agree.
 */
class PaymentEventsContractTest extends IntegrationTest {

    private static final Duration TIMEOUT = Duration.ofSeconds(15);

    @Autowired PaymentProcessor processor;
    @Autowired OutboxRelay relay;

    @Test
    void paymentSucceededMatchesTheContract() {
        UUID orderId = UUID.randomUUID();
        processor.process(TestOrders.order(orderId));

        String value = publishedValue("payments.succeeded", orderId);

        assertThat(Contracts.validate("payment-succeeded.v1.schema.json", value)).isEmpty();
    }

    @Test
    void paymentFailedWithoutDetailMatchesTheContract() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(409)));
        processor.process(TestOrders.order(orderId));

        String value = publishedValue("payments.failed", orderId);

        assertThat(Contracts.validate("payment-failed.v1.schema.json", value)).isEmpty();
        assertThat(value).doesNotContain("detail");
    }

    @Test
    void paymentFailedWithAnOverlongProviderDetailMatchesTheContract() {
        UUID orderId = UUID.randomUUID();
        // The decline code comes from outside; the schema allows at most 256 characters.
        WIREMOCK.stubFor(
                post("/charges")
                        .willReturn(
                                aResponse()
                                        .withStatus(402)
                                        .withHeader("Content-Type", "application/json")
                                        .withBody(
                                                "{\"decline_code\": \"%s\"}"
                                                        .formatted("x".repeat(300)))));
        processor.process(TestOrders.order(orderId));

        String value = publishedValue("payments.failed", orderId);

        assertThat(Contracts.validate("payment-failed.v1.schema.json", value)).isEmpty();
        // The outbox stores JSONB, which normalizes spacing, so read the field rather than match
        // text.
        assertThat(JsonMapper.shared().readTree(value).at("/payload/reason").asString())
                .isEqualTo("CARD_DECLINED");
    }

    private String publishedValue(String topic, UUID orderId) {
        // The reused database may hold unpublished rows from earlier runs, more than one batch,
        // so relay until this order's row is out.
        try {
            assertEventually(
                    "outbox row of " + orderId + " published",
                    TIMEOUT,
                    () -> {
                        relay.relayPending();
                        return isPublished(orderId);
                    });
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
        ConsumerRecord<String, String> record =
                findRecord(topic, r -> orderId.toString().equals(r.key()), TIMEOUT).orElseThrow();
        return record.value();
    }

    private boolean isPublished(UUID orderId) {
        return jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE message_key = :key")
                .param("key", orderId.toString())
                .query(Boolean.class)
                .single();
    }
}
