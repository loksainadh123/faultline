package dev.faultline.payment.observability;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class ContainerMemoryMetricsTest {

    @TempDir Path cgroup;

    @Test
    void theWorkingSetLeavesOutReclaimablePageCache() throws Exception {
        // Values read from the running order-service container (payment-service: same code).
        Files.writeString(cgroup.resolve("memory.current"), "389414912\n");
        Files.writeString(
                cgroup.resolve("memory.stat"),
                "anon 261357568\nfile 126017536\nactive_file 483328\ninactive_file 125534208\n");
        Files.writeString(cgroup.resolve("memory.max"), "402653184\n");
        SimpleMeterRegistry registry = new SimpleMeterRegistry();

        new ContainerMemoryMetrics(cgroup).bindTo(registry);

        assertThat(registry.get("container.memory.working.set").gauge().value())
                .isEqualTo(389414912 - 125534208);
        assertThat(registry.get("container.memory.limit").gauge().value()).isEqualTo(402653184);
    }

    @Test
    void withoutMemoryStatTheWorkingSetIsTheWholeUsage() throws Exception {
        Files.writeString(cgroup.resolve("memory.current"), "1000\n");
        SimpleMeterRegistry registry = new SimpleMeterRegistry();

        new ContainerMemoryMetrics(cgroup).bindTo(registry);

        assertThat(registry.get("container.memory.working.set").gauge().value()).isEqualTo(1000);
    }

    @Test
    void anUnlimitedContainerHasNoLimitValue() throws Exception {
        Files.writeString(cgroup.resolve("memory.current"), "1000\n");
        Files.writeString(cgroup.resolve("memory.max"), "max\n");
        SimpleMeterRegistry registry = new SimpleMeterRegistry();

        new ContainerMemoryMetrics(cgroup).bindTo(registry);

        assertThat(registry.get("container.memory.limit").gauge().value()).isNaN();
    }

    @Test
    void registersNothingOutsideAContainer() {
        SimpleMeterRegistry registry = new SimpleMeterRegistry();

        new ContainerMemoryMetrics(cgroup.resolve("missing")).bindTo(registry);

        assertThat(registry.getMeters()).isEmpty();
    }
}
