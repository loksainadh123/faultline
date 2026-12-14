package dev.faultline.order.support;

import dev.faultline.order.flags.FeatureFlags;
import dev.faultline.order.outbox.OutboxRepository;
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
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.micrometer.metrics.test.autoconfigure.AutoConfigureMetrics;
import org.springframework.boot.micrometer.tracing.test.autoconfigure.AutoConfigureTracing;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.kafka.core.KafkaTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.testcontainers.lifecycle.Startables;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.testcontainers.redpanda.RedpandaContainer;
import org.testcontainers.utility.DockerImageName;

/**
 * Base class for tests that need the real Postgres and a real Kafka-API broker.
 *
 * <p>The containers are started once per JVM (static) and shared by every test class, and every
 * test class shares one Spring context, because all bean overrides live here. With
 * TESTCONTAINERS_REUSE_ENABLE=true (set by the Makefile) they also survive between runs. Tests
 * therefore never assume an empty database: each one works with its own new order IDs.
 *
 * <p>Tracing and metrics are switched on as in production (Spring Boot leaves them off in tests by
 * default); only the OTLP export stays off, because no collector runs in tests. MockMvc includes
 * every servlet filter, so requests run through the HTTP observation as in the running service.
 * These annotations live here, not on subclasses, so all test classes still share one context.
 */
@AutoConfigureTracing
@AutoConfigureMetrics
@AutoConfigureMockMvc
@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.MOCK,
        // The relay is triggered by hand in tests, so make its schedule effectively never fire.
        properties = "outbox.relay.initial-delay=PT1H")
@Import(IntegrationTest.Topics.class)
public abstract class IntegrationTest {

    // Same images as docker-compose.yml, so tests run against what the stack runs.
    static final PostgreSQLContainer POSTGRES =
            new PostgreSQLContainer(
                            DockerImageName.parse("pgvector/pgvector:0.8.7-pg17")
                                    .asCompatibleSubstituteFor("postgres"))
                    .withDatabaseName("orders")
                    .withUsername("orders_svc")
                    .withPassword("test-only")
                    .withReuse(true);

    static final RedpandaContainer REDPANDA =
            new RedpandaContainer("docker.redpanda.com/redpandadata/redpanda:v26.3.2")
                    .withReuse(true);

    /** This JVM's own flags file; absent (no flags) unless a test sets some. */
    private static final Path FLAGS_FILE;

    static {
        Startables.deepStart(POSTGRES, REDPANDA).join();
        try {
            FLAGS_FILE = Files.createTempDirectory("order-flags").resolve("flags.json");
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
    }

    // Spies behave like the real beans unless a test stubs them; they are reset after each test.
    @MockitoSpyBean protected KafkaTemplate<String, String> kafkaTemplate;
    @MockitoSpyBean protected OutboxRepository outboxRepository;

    @Autowired protected JdbcClient jdbc;
    @Autowired private FeatureFlags flags;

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

    protected long countOutboxRows(UUID orderId) {
        return jdbc.sql("SELECT count(*) FROM outbox WHERE message_key = :key")
                .param("key", orderId.toString())
                .query(Long.class)
                .single();
    }

    protected boolean isPublished(UUID orderId) {
        return jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE message_key = :key")
                .param("key", orderId.toString())
                .query(Boolean.class)
                .single();
    }
}
