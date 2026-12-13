package dev.faultline.order;

import static dev.faultline.order.support.Eventually.assertEventually;
import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.outbox.OutboxRelay;
import dev.faultline.order.support.Contracts;
import dev.faultline.order.support.IntegrationTest;
import dev.faultline.order.trace.TraceIdResponseFilter;
import dev.faultline.order.trace.TraceIds;
import io.micrometer.tracing.Span;
import io.micrometer.tracing.Tracer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.common.header.Header;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * One trace must run from the HTTP request, through the outbox, into Kafka and back: that is what
 * lets an on-call engineer (or the agent) follow one order across services.
 */
@ExtendWith(OutputCaptureExtension.class)
class TracingTest extends IntegrationTest {

    private static final String CALLER_SPAN_ID = "00f067aa0ba902b7";

    @Autowired MockMvc mvc;
    @Autowired OutboxRelay relay;
    @Autowired OrderService orderService;
    @Autowired Tracer tracer;
    @Autowired JsonMapper json;

    @Test
    void continuesTheCallersTraceThroughTheOutboxIntoKafka() throws Exception {
        String traceId = TraceIds.newTraceId();

        MvcResult response =
                mvc.perform(
                                post("/orders")
                                        .header("traceparent", traceparent(traceId))
                                        .contentType(MediaType.APPLICATION_JSON)
                                        .content(orderBody()))
                        .andExpect(status().isCreated())
                        .andReturn();
        UUID orderId = orderIdOf(response);

        assertThat(response.getResponse().getHeader(TraceIdResponseFilter.RESPONSE_HEADER))
                .isEqualTo(traceId);
        String stored = storedTraceparent(orderId);
        assertThat(stored)
                .as("outbox row continues the caller's trace")
                .startsWith("00-" + traceId);
        assertThat(spanId(stored))
                .as("the server span is a child, not the caller's span")
                .isNotEqualTo(CALLER_SPAN_ID);

        ConsumerRecord<String, String> record = publish(orderId);

        String sent = header(record, "traceparent");
        assertThat(sent).as("Kafka header continues the same trace").startsWith("00-" + traceId);
        assertThat(spanId(sent))
                .as("a new producer span below the relay's span")
                .isNotEqualTo(spanId(stored));
        assertThat(json.readTree(record.value()).path("trace_id").asString()).isEqualTo(traceId);
    }

    @Test
    void withoutACallerTheResponseAndTheEventShareANewTrace() throws Exception {
        MvcResult response =
                mvc.perform(
                                post("/orders")
                                        .contentType(MediaType.APPLICATION_JSON)
                                        .content(orderBody()))
                        .andExpect(status().isCreated())
                        .andReturn();
        String traceId = response.getResponse().getHeader(TraceIdResponseFilter.RESPONSE_HEADER);

        assertThat(TraceIds.isValid(traceId)).as(traceId).isTrue();
        JsonNode event = json.readTree(publish(orderIdOf(response)).value());
        assertThat(event.path("trace_id").asString()).isEqualTo(traceId);
    }

    @Test
    void thePaymentListenerLogsUnderThePaymentsTrace(CapturedOutput output) throws Exception {
        Order order =
                orderService.create("customer-trace", List.of(new RequestedItem("SKU-0006", 1)));
        Span producer = tracer.nextSpan().name("test payment-service").start();
        try (Tracer.SpanInScope scope = tracer.withSpan(producer)) {
            kafkaTemplate
                    .send(
                            "payments.succeeded",
                            order.id().toString(),
                            Contracts.example("payment-succeeded.v1.json")
                                    .replace(
                                            "0b6f3e2a-1c4d-4e5f-8a9b-0c1d2e3f4a5b",
                                            order.id().toString())
                                    .replaceFirst(
                                            "\"event_id\": \"[0-9a-f-]+\"",
                                            "\"event_id\": \"" + UUID.randomUUID() + "\""))
                    .get();
        } finally {
            producer.end();
        }

        String expected = "\"trace_id\":\"" + producer.context().traceId() + "\"";
        assertEventually(
                "log line for the PAID order carries the producer's trace ID",
                Duration.ofSeconds(20),
                () ->
                        output.getOut()
                                .lines()
                                .anyMatch(line ->
                                        line.contains("order " + order.id() + " is now PAID")
                                                && line.contains(expected)));
    }

    private static String traceparent(String traceId) {
        return "00-" + traceId + "-" + CALLER_SPAN_ID + "-01";
    }

    private static String spanId(String traceparent) {
        return traceparent.split("-")[2];
    }

    private static String orderBody() {
        return """
        {"customer_id": "customer-trace", "items": [{"sku": "SKU-0008", "quantity": 1}]}
        """;
    }

    private UUID orderIdOf(MvcResult response) throws Exception {
        return UUID.fromString(
                json.readTree(response.getResponse().getContentAsString())
                        .path("order_id")
                        .asString());
    }

    private String storedTraceparent(UUID orderId) {
        return jdbc.sql("SELECT trace_headers ->> 'traceparent' FROM outbox WHERE message_key = :k")
                .param("k", orderId.toString())
                .query(String.class)
                .single();
    }

    private ConsumerRecord<String, String> publish(UUID orderId) {
        for (int attempt = 0; attempt < 20 && !isPublished(orderId); attempt++) {
            relay.relayPending();
        }
        return findRecord(
                        "orders.created",
                        r -> r.key().equals(orderId.toString()),
                        Duration.ofSeconds(15))
                .orElseThrow();
    }

    private static String header(ConsumerRecord<String, String> record, String name) {
        Header header = record.headers().lastHeader(name);
        assertThat(header).as("record has a " + name + " header").isNotNull();
        return new String(header.value(), StandardCharsets.UTF_8);
    }
}
