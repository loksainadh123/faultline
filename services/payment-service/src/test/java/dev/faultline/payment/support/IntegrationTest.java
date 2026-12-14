package dev.faultline.payment.support;

import static com.github.tomakehurst.wiremock.client.WireMock.aResponse;
import static com.github.tomakehurst.wiremock.client.WireMock.okJson;
import static com.github.tomakehurst.wiremock.client.WireMock.post;
import static com.github.tomakehurst.wiremock.core.WireMockConfiguration.wireMockConfig;

import com.github.tomakehurst.wiremock.WireMockServer;
import dev.faultline.payment.flags.FeatureFlags;
import dev.faultline.payment.orders.OrderCreatedParser;
import dev.faultline.payment.outbox.OutboxRepository;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerRegistry;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;
import java.util.function.Predicate;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.micrometer.metrics.test.autoconfigure.AutoConfigureMetrics;
import org.springframework.boot.micrometer.tracing.test.autoconfigure.AutoConfigureTracing;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.kafka.config.KafkaListenerEndpointRegistry;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.lifecycle.Startables;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.redpanda.RedpandaContainer;
import org.testcontainers.utility.DockerImageName;

/**
 * Base class for tests that need the real Postgres, Redis and Kafka-API broker, with WireMock
 * standing in for the payment provider and inventory-service.
 *
 * <p>The containers and WireMock are started once per JVM and every test class shares one Spring
 * context. Tests never assume empty state: each works with its own new order IDs, and WireMock
 * request checks always filter by order ID.
 *
 * <p>Tracing and metrics are switched on as in production (Spring Boot leaves them off in tests by
 * default); only the OTLP export stays off, because no collector runs in tests. The annotations
 * live here, not on subclasses, so all test classes still share one context.
 */
@AutoConfigureTracing
@AutoConfigureMetrics
@AutoConfigureMockMvc
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.MOCK,
        properties = {
            // The relay is triggered by hand in tests, so make its schedule effectively never fire.
            "outbox.relay.initial-delay=PT1H",
            // The reused broker still holds messages from earlier runs, some never committed
            // (a JVM that exited mid-retry). A new consumer group per run that starts at the end
            // keeps them from leaking into this run's tests.
            "spring.kafka.consumer.group-id=payment-service-test-${random.uuid}",
            "spring.kafka.consumer.auto-offset-reset=latest",
            // Small numbers so the tests run in seconds instead of minutes. The read timeout keeps
            // headroom: a cold first call measured 85-98 ms alone but passed 500 ms once while the
            // JVM, three containers and the stack competed for CPU.
            "clients.provider.read-timeout=1s",
            "clients.inventory.read-timeout=1s",
            "resilience4j.retry.instances.provider.wait-duration=10ms",
            "resilience4j.circuitbreaker.instances.provider.sliding-window-size=4",
            "resilience4j.circuitbreaker.instances.provider.minimum-number-of-calls=4",
            // Stays open for the rest of a test once it opened; reset before each test.
            "resilience4j.circuitbreaker.instances.provider.wait-duration-in-open-state=1h",
            "payments.redelivery.initial-interval=100ms",
            "payments.redelivery.max-interval=200ms",
            "payments.redelivery.max-elapsed=1s"
        })
@Import(IntegrationTest.Topics.class)
public abstract class IntegrationTest {

    // Same images as docker-compose.yml, so tests run against what the stack runs.
    static final PostgreSQLContainer POSTGRES =
            new PostgreSQLContainer(
                            DockerImageName.parse("pgvector/pgvector:0.8.7-pg17")
                                    .asCompatibleSubstituteFor("postgres"))
                    .withDatabaseName("payments")
                    .withUsername("payments_svc")
                    .withPassword("test-only")
                    .withReuse(true);

    static final RedpandaContainer REDPANDA =
            new RedpandaContainer("docker.redpanda.com/redpandadata/redpanda:v26.3.2")
                    .withReuse(true);

    protected static final GenericContainer<?> REDIS =
            new GenericContainer<>("redis:8.12.2-alpine").withExposedPorts(6379).withReuse(true);

    /** One server plays both the provider (/charges) and inventory-service (/reservations). */
    protected static final WireMockServer WIREMOCK =
            new WireMockServer(wireMockConfig().dynamicPort());

    /** This JVM's own flags file; absent (no flags) unless a test sets some. */
    private static final Path FLAGS_FILE;

    static {
        Startables.deepStart(POSTGRES, REDPANDA, REDIS).join();
        WIREMOCK.start();
        try {
            FLAGS_FILE = Files.createTempDirectory("payment-flags").resolve("flags.json");
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    @DynamicPropertySource
    static void containerProperties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", POSTGRES::getJdbcUrl);
        registry.add("spring.datasource.username", POSTGRES::getUsername);
        registry.add("spring.datasource.password", POSTGRES::getPassword);
        registry.add("spring.kafka.bootstrap-servers", REDPANDA::getBootstrapServers);
        registry.add("spring.data.redis.host", REDIS::getHost);
        registry.add("spring.data.redis.port", () -> REDIS.getMappedPort(6379));
        registry.add("clients.provider.base-url", WIREMOCK::baseUrl);
        registry.add("clients.inventory.base-url", WIREMOCK::baseUrl);
        registry.add("faultline.flags.file", FLAGS_FILE::toString);
    }

    /** Topics are created explicitly, as infra/redpanda/create-topics.sh does for the stack. */
    @TestConfiguration(proxyBeanMethods = false)
    static class Topics {
        @Bean
        NewTopic ordersCreated() {
            return new NewTopic("orders.created", 3, (short) 1);
        }

        @Bean
        NewTopic paymentsSucceeded() {
            return new NewTopic("payments.succeeded", 3, (short) 1);
        }

        @Bean
        NewTopic paymentsFailed() {
            return new NewTopic("payments.failed", 3, (short) 1);
        }

        @Bean
        NewTopic paymentsDlq() {
            return new NewTopic("payments.dlq", 3, (short) 1);
        }
    }

    // Spies behave like the real beans unless a test stubs them; they are reset after each test.
    @MockitoSpyBean protected OrderCreatedParser parser;

    @MockitoSpyBean protected OutboxRepository outboxRepository;

    @Autowired protected JdbcClient jdbc;
    @Autowired private FeatureFlags flags;
    @Autowired private CircuitBreakerRegistry breakers;
    @Autowired private KafkaListenerEndpointRegistry listeners;

    /**
     * With auto-offset-reset=latest, a message published before the listener has its partitions
     * would be skipped. Spring fixes the start position during assignment, so waiting for it is
     * enough.
     */
    @BeforeEach
    void waitForPartitionAssignment() throws InterruptedException {
        Eventually.assertEventually(
                "listener has its partitions",
                Duration.ofSeconds(30),
                () ->
                        listeners.getListenerContainers().stream()
                                .allMatch(c ->
                                        c.getAssignedPartitions() != null
                                                && !c.getAssignedPartitions().isEmpty()));
    }

    /** Default answers: stock is available and the charge succeeds. Tests override as needed. */
    @BeforeEach
    void resetDependencies() {
        WIREMOCK.resetAll();
        WIREMOCK.stubFor(post("/reservations").willReturn(aResponse().withStatus(201)));
        WIREMOCK.stubFor(
                post("/charges")
                        .willReturn(
                                okJson(
                                        """
                                        {"status": "succeeded", "charge_id": "ch_test"}
                                        """)));
        providerBreaker().reset();
    }

    /** Writes the flags file and applies it at once, as the service would within a second. */
    protected void setFlags(String json) throws IOException {
        Files.writeString(FLAGS_FILE, json);
        flags.reload();
    }

    @AfterEach
    void clearFlags() throws IOException {
        Files.deleteIfExists(FLAGS_FILE);
        flags.reload();
    }

    protected CircuitBreaker providerBreaker() {
        return breakers.circuitBreaker("provider");
    }

    protected Optional<Map<String, Object>> payment(UUID orderId) {
        return jdbc
                .sql("SELECT * FROM payments WHERE order_id = :orderId")
                .param("orderId", orderId)
                .query()
                .listOfRows()
                .stream()
                .findFirst();
    }

    protected long countPayments(UUID orderId) {
        return jdbc.sql("SELECT count(*) FROM payments WHERE order_id = :orderId")
                .param("orderId", orderId)
                .query(Long.class)
                .single();
    }

    protected long countOutboxRows(UUID orderId) {
        return jdbc.sql("SELECT count(*) FROM outbox WHERE message_key = :key")
                .param("key", orderId.toString())
                .query(Long.class)
                .single();
    }

    /** Reads a topic from the beginning until a record matches, or fails after the timeout. */
    protected Optional<ConsumerRecord<String, String>> findRecord(
            String topic, Predicate<ConsumerRecord<String, String>> match, Duration timeout) {
        Map<String, Object> config =
                Map.of(
                        ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG,
                        REDPANDA.getBootstrapServers(),
                        ConsumerConfig.GROUP_ID_CONFIG,
                        "test-" + UUID.randomUUID(),
                        ConsumerConfig.AUTO_OFFSET_RESET_CONFIG,
                        "earliest",
                        ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG,
                        StringDeserializer.class,
                        ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG,
                        StringDeserializer.class);
        try (KafkaConsumer<String, String> consumer = new KafkaConsumer<>(config)) {
            consumer.subscribe(List.of(topic));
            long deadline = System.nanoTime() + timeout.toNanos();
            while (System.nanoTime() < deadline) {
                for (ConsumerRecord<String, String> record :
                        consumer.poll(Duration.ofMillis(200))) {
                    if (match.test(record)) {
                        return Optional.of(record);
                    }
                }
            }
        }
        return Optional.empty();
    }
}
