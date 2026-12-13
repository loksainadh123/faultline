package dev.faultline.payment;

import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.matching;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static dev.faultline.payment.support.Eventually.assertEventually;
import static org.assertj.core.api.Assertions.assertThat;

import dev.faultline.payment.outbox.OutboxRelay;
import dev.faultline.payment.support.IntegrationTest;
import dev.faultline.payment.support.TestOrders;
import io.micrometer.tracing.Span;
import io.micrometer.tracing.Tracer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.UUID;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.common.header.Header;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.kafka.core.KafkaTemplate;
import tools.jackson.databind.json.JsonMapper;

/**
 * A payment must join the order's trace: the calls to inventory-service and the provider, the
 * payment event, and a dead-lettered message all carry it. Here a test span plays order-service.
 */
class TracingTest extends IntegrationTest {

    private static final Duration TIMEOUT = Duration.ofSeconds(20);

    @Autowired KafkaTemplate<String, String> kafka;
    @Autowired Tracer tracer;
    @Autowired OutboxRelay relay;

    @Test
    void thePaymentContinuesTheOrdersTraceDownstream() throws Exception {
        UUID orderId = UUID.randomUUID();

        String traceId = publishUnderNewTrace(orderId.toString(), TestOrders.json(orderId));

        assertEventually("payment recorded", TIMEOUT, () -> payment(orderId).isPresent());
        // Any span ID and any flags: OpenTelemetry sends 03 (sampled + W3C level 2 "random trace
        // ID").
        String sameTrace = "00-" + traceId + "-[0-9a-f]{16}-[0-9a-f]{2}";
        WIREMOCK.verify(
                postRequestedFor(urlEqualTo("/reservations"))
                        .withRequestBody(
                                matchingJsonPath("$.order_id", equalTo(orderId.toString())))
                        .withHeader("traceparent", matching(sameTrace)));
        WIREMOCK.verify(
                postRequestedFor(urlEqualTo("/charges"))
                        .withRequestBody(
                                matchingJsonPath("$.order_id", equalTo(orderId.toString())))
                        .withHeader("traceparent", matching(sameTrace)));

        ConsumerRecord<String, String> event = publishedEvent(orderId);
        assertThat(header(event, "traceparent")).startsWith("00-" + traceId);
        assertThat(JsonMapper.shared().readTree(event.value()).path("trace_id").asString())
                .isEqualTo(traceId);
    }

    @Test
    void aDeadLetteredMessageKeepsItsTrace() throws Exception {
        String key = UUID.randomUUID().toString();

        String traceId = publishUnderNewTrace(key, "not json");

        ConsumerRecord<String, String> dead =
                findRecord("payments.dlq", r -> key.equals(r.key()), TIMEOUT).orElseThrow();
        assertThat(header(dead, "traceparent")).startsWith("00-" + traceId);
    }

    /** Sends as order-service would: from inside a span, so the record carries its traceparent. */
    private String publishUnderNewTrace(String key, String value) throws Exception {
        Span span = tracer.nextSpan().name("test order-service").start();
        try (Tracer.SpanInScope scope = tracer.withSpan(span)) {
            kafka.send("orders.created", key, value).get();
        } finally {
            span.end();
        }
        return span.context().traceId();
    }

    private ConsumerRecord<String, String> publishedEvent(UUID orderId) throws Exception {
        // The reused database may hold unpublished rows from earlier runs, more than one batch.
        assertEventually(
                "outbox row of " + orderId + " published",
                TIMEOUT,
                () -> {
                    relay.relayPending();
                    return jdbc.sql(
                                    "SELECT published_at IS NOT NULL FROM outbox"
                                            + " WHERE message_key = :key")
                            .param("key", orderId.toString())
                            .query(Boolean.class)
                            .single();
                });
        return findRecord("payments.succeeded", r -> orderId.toString().equals(r.key()), TIMEOUT)
                .orElseThrow();
    }

    private static String header(ConsumerRecord<String, String> record, String name) {
        Header header = record.headers().lastHeader(name);
        assertThat(header).as("record has a " + name + " header").isNotNull();
        return new String(header.value(), StandardCharsets.UTF_8);
    }
}
