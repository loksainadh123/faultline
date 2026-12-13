package dev.faultline.order;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import dev.faultline.order.outbox.OutboxRelay;
import dev.faultline.order.support.IntegrationTest;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

/** The metrics Prometheus scrapes, and that the dashboards and alert rules depend on. */
class MetricsTest extends IntegrationTest {

    @Autowired MockMvc mvc;
    @Autowired OutboxRelay relay;

    @Test
    void exposesTheMetricsTheDashboardsAndAlertsUse() throws Exception {
        mvc.perform(
                        post("/orders")
                                .contentType(MediaType.APPLICATION_JSON)
                                .content(
                                        """
                                        {"customer_id": "customer-metrics",
                                         "items": [{"sku": "SKU-0002", "quantity": 1}]}
                                        """))
                .andExpect(status().isCreated());
        relay.relayPending();

        String scrape =
                mvc.perform(get("/actuator/prometheus"))
                        .andExpect(status().isOk())
                        .andReturn()
                        .getResponse()
                        .getContentAsString();

        assertThat(scrape)
                // RED metrics, with a bucket boundary exactly at the 300 ms p99 SLO.
                .contains("http_server_requests_seconds_bucket{")
                .containsPattern("http_server_requests_seconds_bucket\\{[^}]*le=\"0\\.3\"")
                .containsPattern(
                        "http_server_requests_seconds_count\\{[^}]*status=\"201\"[^}]*uri=\"/orders\"")
                // Database pool usage.
                .contains("hikaricp_connections_active{")
                .contains("hikaricp_connections_max{")
                // JVM memory.
                .contains("jvm_memory_used_bytes{")
                // How long publishing from the outbox takes.
                .contains("outbox_publish_seconds_count{");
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
