package dev.faultline.payment.observability;

import io.micrometer.observation.ObservationPredicate;
import java.nio.file.Path;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.server.observation.ServerRequestObservationContext;

@Configuration(proxyBeanMethods = false)
public class ObservabilityConfig {

    /**
     * A JDBC observation with no parent belongs to no request or message, for example the outbox
     * relay polling every 500 ms. Recording it would fill Tempo with one-span traces and hide the
     * real ones, so it is dropped. Queries made while serving something keep their span.
     */
    @Bean
    ObservationPredicate dropParentlessJdbcObservations() {
        return (name, context) ->
                !(name.startsWith("jdbc.") && context.getParentObservation() == null);
    }

    /**
     * Docker's health check (every 5 s) and Prometheus' scrape (every 15 s) would each be a trace,
     * dozens a minute, burying the real ones in Tempo. Their requests are not observed at all, so
     * they also have no http_server_requests metrics; dashboards leave these paths out anyway. The
     * readiness check's SELECT 1 then has no parent and is dropped by the rule above.
     */
    @Bean
    ObservationPredicate dropHealthChecksAndScrapes() {
        return (name, context) ->
                !(context instanceof ServerRequestObservationContext request
                        && isHealthCheckOrScrape(request.getCarrier().getRequestURI()));
    }

    static boolean isHealthCheckOrScrape(String path) {
        return path.startsWith("/health/") || path.startsWith("/actuator/");
    }

    /** cgroup v2, as mounted in every Docker container. */
    @Bean
    ContainerMemoryMetrics containerMemoryMetrics() {
        return new ContainerMemoryMetrics(Path.of("/sys/fs/cgroup"));
    }
}
