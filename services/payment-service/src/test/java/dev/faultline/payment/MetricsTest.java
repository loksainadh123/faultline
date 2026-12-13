package dev.faultline.payment;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import dev.faultline.payment.payment.PaymentProcessor;
import dev.faultline.payment.support.IntegrationTest;
import dev.faultline.payment.support.TestOrders;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.test.web.servlet.MockMvc;

/** The metrics Prometheus scrapes, and that the dashboards and alert rules depend on. */
class MetricsTest extends IntegrationTest {

    @Autowired MockMvc mvc;
    @Autowired PaymentProcessor processor;

    @Test
    void exposesTheMetricsTheDashboardsAndAlertsUse() throws Exception {
        processor.process(TestOrders.order(UUID.randomUUID()));

        String scrape =
                mvc.perform(get("/actuator/prometheus"))
                        .andExpect(status().isOk())
                        .andReturn()
                        .getResponse()
                        .getContentAsString();

        assertThat(scrape)
                // Calls to the provider and inventory-service, with a bucket at 300 ms.
                .containsPattern("http_client_requests_seconds_bucket\\{[^}]*le=\"0\\.3\"")
                .containsPattern("http_client_requests_seconds_count\\{[^}]*uri=\"/charges\"")
                .containsPattern("http_client_requests_seconds_count\\{[^}]*uri=\"/reservations\"")
                // Circuit breaker state, for "provider down" scenarios.
                .contains("resilience4j_circuitbreaker_state{")
                // Database pool usage and JVM memory.
                .contains("hikaricp_connections_active{")
                .contains("jvm_memory_used_bytes{");
    }

    @Test
    void healthChecksAndScrapesAreNotObserved() throws Exception {
        mvc.perform(get("/health/ready")).andExpect(status().isOk());
        mvc.perform(get("/actuator/prometheus")).andExpect(status().isOk());

        String scrape =
                mvc.perform(get("/actuator/prometheus"))
                        .andExpect(status().isOk())
                        .andReturn()
                        .getResponse()
                        .getContentAsString();

        assertThat(scrape)
                .doesNotContain("uri=\"/health/ready\"")
                .doesNotContain("uri=\"/actuator/prometheus\"");
    }
}
