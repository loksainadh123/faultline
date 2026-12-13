package dev.faultline.payment.observability;

import io.micrometer.observation.ObservationPredicate;
import java.nio.file.Path;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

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

    /** cgroup v2, as mounted in every Docker container. */
    @Bean
    ContainerMemoryMetrics containerMemoryMetrics() {
        return new ContainerMemoryMetrics(Path.of("/sys/fs/cgroup"));
    }
}
