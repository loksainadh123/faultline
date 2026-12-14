package dev.faultline.payment.payment;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.equalTo;
import static com.github.tomakehurst.wiremock.client.WireMock.equalToJson;
import static com.github.tomakehurst.wiremock.client.WireMock.exactly;
import static com.github.tomakehurst.wiremock.client.WireMock.matchingJsonPath;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.client.WireMock.postRequestedFor;
import static com.github.tomakehurst.wiremock.client.WireMock.urlEqualTo;
import static com.github.tomakehurst.wiremock.stubbing.Scenario.STARTED;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;

import com.github.tomakehurst.wiremock.matching.RequestPatternBuilder;
import dev.faultline.payment.errors.PermanentException;
import dev.faultline.payment.errors.TransientException;
import dev.faultline.payment.support.IntegrationTest;
import dev.faultline.payment.support.TestOrders;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.testcontainers.DockerClientFactory;

/**
 * Calls the processor directly (no Kafka), against real Postgres and Redis and a WireMock provider
 * and inventory-service.
 */
class PaymentProcessorTest extends IntegrationTest {

    @Autowired PaymentProcessor processor;
    @Autowired PaymentRepository payments;
    @Autowired StringRedisTemplate redis;

    @Test
    void chargesTheOrderAndRecordsTheSuccessWithItsEvent() {
        UUID orderId = UUID.randomUUID();

        processor.process(TestOrders.order(orderId));

        Map<String, Object> payment = payment(orderId).orElseThrow();
        assertThat(payment.get("status")).isEqualTo("SUCCEEDED");
        assertThat(payment.get("amount_cents")).isEqualTo(TestOrders.TOTAL_CENTS);
        assertThat(payment.get("provider_charge_id")).isEqualTo("ch_test");
        assertThat(countOutboxRows(orderId)).isEqualTo(1);
        WIREMOCK.verify(
                exactly(1),
                postRequestedFor(urlEqualTo("/reservations"))
                        .withRequestBody(
                                equalToJson(
                                        """
                                        {"order_id": "%s", "items": [
                                          {"sku": "SKU-0001", "quantity": 2},
                                          {"sku": "SKU-0003", "quantity": 1}]}
                                        """
                                                .formatted(orderId))));
        WIREMOCK.verify(
                exactly(1),
                postRequestedFor(urlEqualTo("/charges"))
                        .withHeader("Idempotency-Key", equalTo("order-" + orderId))
                        .withRequestBody(
                                equalToJson(
                                        """
                                        {"order_id": "%s", "amount_cents": 5497, "currency": "USD"}
                                        """
                                                .formatted(orderId))));
    }

    @Test
    void aFailingOutboxWriteRollsBackThePayment() {
        UUID orderId = UUID.randomUUID();
        doThrow(new DataAccessResourceFailureException("simulated"))
                .when(outboxRepository)
                .add(any(), any(), eq(orderId.toString()), any(), any(), any());

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(DataAccessResourceFailureException.class);

        // No payment without its event: the redelivery will record both.
        assertThat(payment(orderId)).isEmpty();
    }

    @Test
    void aDuplicateEventForAPaidOrderCallsNothing() {
        UUID orderId = UUID.randomUUID();
        processor.process(TestOrders.order(orderId));

        // A redelivery, or a second event for the same order with a new event_id.
        processor.process(TestOrders.order(orderId));

        assertThat(countPayments(orderId)).isEqualTo(1);
        assertThat(countOutboxRows(orderId)).isEqualTo(1);
        WIREMOCK.verify(exactly(1), reservationsFor(orderId));
        WIREMOCK.verify(exactly(1), chargesFor(orderId));
    }

    @Test
    void theNewReceiptFormatFailsEveryOrderBeforeAnythingIsReservedOrCharged() throws Exception {
        UUID orderId = UUID.randomUUID();
        setFlags("{\"new_receipt_format\": true}");

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(NullPointerException.class);

        assertThat(payment(orderId)).isEmpty();
        WIREMOCK.verify(exactly(0), reservationsFor(orderId));
        WIREMOCK.verify(exactly(0), chargesFor(orderId));
    }

    @Test
    void outOfStockFailsThePaymentWithoutCharging() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(409)));

        processor.process(TestOrders.order(orderId));

        assertFailed(orderId, "OUT_OF_STOCK");
        WIREMOCK.verify(exactly(0), chargesFor(orderId));
    }

    @Test
    void aDeclinedCardFailsThePaymentButDoesNotTripTheBreaker() {
        WIREMOCK.stubFor(
                post("/charges")
                        .willReturn(
                                aResponse()
                                        .withStatus(402)
                                        .withHeader("Content-Type", "application/json")
                                        .withBody(
                                                """
                                                {"status": "declined", "decline_code": "insufficient_funds"}
                                                """)));

        // More declines than the breaker's minimum-number-of-calls (4 in tests).
        for (int i = 0; i < 5; i++) {
            UUID orderId = UUID.randomUUID();
            processor.process(TestOrders.order(orderId));
            assertFailed(orderId, "CARD_DECLINED");
            assertThat(payment(orderId).orElseThrow().get("failure_detail"))
                    .isEqualTo("insufficient_funds");
            WIREMOCK.verify(exactly(1), chargesFor(orderId)); // a decline is not retried
        }
        assertThat(providerBreaker().getState()).isEqualTo(CircuitBreaker.State.CLOSED);
    }

    @Test
    void aTransient5xxIsRetriedWithTheSameIdempotencyKey() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(
                post("/charges")
                        .inScenario("flaky")
                        .whenScenarioStateIs(STARTED)
                        .willReturn(aResponse().withStatus(503))
                        .willSetStateTo("recovered"));
        WIREMOCK.stubFor(
                post("/charges")
                        .inScenario("flaky")
                        .whenScenarioStateIs("recovered")
                        .willReturn(
                                aResponse()
                                        .withStatus(200)
                                        .withHeader("Content-Type", "application/json")
                                        .withBody("{\"charge_id\": \"ch_retried\"}")));

        processor.process(TestOrders.order(orderId));

        assertThat(payment(orderId).orElseThrow().get("provider_charge_id"))
                .isEqualTo("ch_retried");
        WIREMOCK.verify(
                exactly(2),
                chargesFor(orderId).withHeader("Idempotency-Key", equalTo("order-" + orderId)));
    }

    @Test
    void persistent5xxFailsThePaymentAfterThreeAttempts() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/charges").willReturn(aResponse().withStatus(503)));

        processor.process(TestOrders.order(orderId));

        assertFailed(orderId, "PROVIDER_ERROR");
        WIREMOCK.verify(exactly(3), chargesFor(orderId));
    }

    @Test
    void repeated5xxOpenTheBreaker() {
        WIREMOCK.stubFor(post("/charges").willReturn(aResponse().withStatus(503)));
        UUID first = UUID.randomUUID();
        UUID second = UUID.randomUUID();

        processor.process(TestOrders.order(first)); // 3 failed calls, below the minimum of 4

        // The 4th call opens the breaker, so the retry of the second order is refused. Its
        // first attempt was sent, so it must not be marked failed.
        assertThatThrownBy(() -> processor.process(TestOrders.order(second)))
                .isInstanceOf(TransientException.class);
        assertThat(providerBreaker().getState()).isEqualTo(CircuitBreaker.State.OPEN);
        assertFailed(first, "PROVIDER_ERROR");
        assertThat(payment(second)).isEmpty();
    }

    @Test
    void repeatedInProgressAnswersOpenTheBreaker() {
        // What a slow provider looks like after the first timeout: our retries find the first
        // attempt still running.
        WIREMOCK.stubFor(post("/charges").willReturn(aResponse().withStatus(409)));

        for (int i = 0; i < 4; i++) { // the breaker's minimum-number-of-calls in tests
            UUID orderId = UUID.randomUUID();
            assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                    .isInstanceOf(TransientException.class)
                    .hasMessageContaining("still processing");
            WIREMOCK.verify(exactly(1), chargesFor(orderId)); // an answer, so not retried
            assertThat(payment(orderId)).isEmpty();
        }
        assertThat(providerBreaker().getState()).isEqualTo(CircuitBreaker.State.OPEN);
    }

    @Test
    void anOpenBreakerFailsANewOrderWithoutCallingTheProvider() {
        UUID orderId = UUID.randomUUID();
        providerBreaker().transitionToOpenState();

        processor.process(TestOrders.order(orderId));

        assertFailed(orderId, "PROVIDER_UNAVAILABLE");
        WIREMOCK.verify(exactly(0), chargesFor(orderId));
    }

    @Test
    void anOpenBreakerDoesNotFailAnOrderWhoseEarlierChargeHasAnUnknownOutcome() {
        UUID orderId = UUID.randomUUID();
        payments.markChargeSent(orderId, Instant.now()); // an earlier attempt timed out
        providerBreaker().transitionToOpenState();

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(TransientException.class);

        assertThat(payment(orderId)).isEmpty();
    }

    @Test
    void aTimeoutLeavesThePaymentOpenForRedelivery() {
        UUID orderId = UUID.randomUUID();
        // Longer than the 1 s read timeout used in tests.
        WIREMOCK.stubFor(
                post("/charges").willReturn(aResponse().withStatus(200).withFixedDelay(1500)));

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(TransientException.class)
                .hasMessageContaining("outcome unknown");

        assertThat(payment(orderId)).isEmpty();
        assertThat(payments.wasChargeSent(orderId)).isTrue();
        WIREMOCK.verify(exactly(3), chargesFor(orderId));
    }

    @Test
    void anUnavailableInventoryIsTransientAndNothingIsCharged() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(503)));

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(TransientException.class);

        assertThat(payment(orderId)).isEmpty();
        WIREMOCK.verify(exactly(0), chargesFor(orderId));
    }

    @Test
    void aRejectedReservationIsPermanent() {
        UUID orderId = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(400)));

        assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                .isInstanceOf(PermanentException.class);
    }

    @Test
    void anOrderLockedByAnotherConsumerIsRetriedLater() {
        UUID orderId = UUID.randomUUID();
        redis.opsForValue().set("payment:lock:" + orderId, "someone-else");
        try {
            assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                    .isInstanceOf(TransientException.class)
                    .hasMessageContaining("processed elsewhere");
            WIREMOCK.verify(exactly(0), reservationsFor(orderId));
        } finally {
            redis.delete("payment:lock:" + orderId);
        }
    }

    @Test
    void theLockIsReleasedAfterProcessingEvenOnFailure() {
        UUID paid = UUID.randomUUID();
        processor.process(TestOrders.order(paid));
        assertThat(redis.hasKey("payment:lock:" + paid)).isFalse();

        UUID failing = UUID.randomUUID();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(503)));
        assertThatThrownBy(() -> processor.process(TestOrders.order(failing)))
                .isInstanceOf(TransientException.class);
        assertThat(redis.hasKey("payment:lock:" + failing)).isFalse();
    }

    @Test
    void withRedisDownNothingIsProcessed() {
        UUID orderId = UUID.randomUUID();
        var docker = DockerClientFactory.instance().client();
        docker.pauseContainerCmd(REDIS.getContainerId()).exec();
        try {
            assertThatThrownBy(() -> processor.process(TestOrders.order(orderId)))
                    .isInstanceOf(TransientException.class)
                    .hasMessageContaining("redis unavailable");
        } finally {
            docker.unpauseContainerCmd(REDIS.getContainerId()).exec();
        }
        WIREMOCK.verify(exactly(0), reservationsFor(orderId));
        WIREMOCK.verify(exactly(0), chargesFor(orderId));
    }

    private void assertFailed(UUID orderId, String reason) {
        Map<String, Object> payment = payment(orderId).orElseThrow();
        assertThat(payment.get("status")).isEqualTo("FAILED");
        assertThat(payment.get("failure_reason")).isEqualTo(reason);
        assertThat(countOutboxRows(orderId)).isEqualTo(1);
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
