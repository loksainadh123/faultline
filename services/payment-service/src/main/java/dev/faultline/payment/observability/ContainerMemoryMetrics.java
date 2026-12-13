package dev.faultline.payment.observability;

import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.binder.MeterBinder;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * The container's working set and memory limit, read from its own cgroup (v2). JVM metrics only see
 * the JVM's own pools; the cgroup also counts thread stacks, native buffers and the page cache.
 *
 * <p>The working set is {@code memory.current} minus {@code inactive_file}: page cache the kernel
 * reclaims before it resorts to the OOM killer. Raw {@code memory.current} sits near the limit on
 * any service that has read files (measured: 371 of 384 MiB on an idle order-service, 120 MiB of it
 * reclaimable), so "memory pressure" alerts on working set / limit. Same definition as cAdvisor's
 * {@code container_memory_working_set_bytes} and as {@code docker stats}.
 *
 * <p>Outside a container (tests on a laptop) the files don't exist and no gauge is registered.
 */
public class ContainerMemoryMetrics implements MeterBinder {

    private final Path usageFile;
    private final Path statFile;
    private final Path limitFile;

    public ContainerMemoryMetrics(Path cgroupDir) {
        this.usageFile = cgroupDir.resolve("memory.current");
        this.statFile = cgroupDir.resolve("memory.stat");
        this.limitFile = cgroupDir.resolve("memory.max");
    }

    @Override
    public void bindTo(MeterRegistry registry) {
        if (!Files.isReadable(usageFile)) {
            return;
        }
        Gauge.builder("container.memory.working.set", this::workingSet)
                .description("Memory this container's cgroup uses, minus reclaimable page cache")
                .baseUnit("bytes")
                .register(registry);
        Gauge.builder("container.memory.limit", () -> read(limitFile))
                .description("This container's cgroup memory limit (absent when unlimited)")
                .baseUnit("bytes")
                .register(registry);
    }

    double workingSet() {
        double usage = read(usageFile);
        return Math.max(0, usage - inactiveFile());
    }

    /** 0 when memory.stat can't be read: the gauge then over-reports instead of vanishing. */
    private double inactiveFile() {
        try {
            for (String line : Files.readAllLines(statFile)) {
                if (line.startsWith("inactive_file ")) {
                    return Double.parseDouble(line.substring("inactive_file ".length()).trim());
                }
            }
        } catch (IOException | NumberFormatException e) {
            // fall through
        }
        return 0;
    }

    /** NaN when unreadable or unlimited ("max"): Prometheus then drops the sample. */
    static double read(Path file) {
        try {
            String value = Files.readString(file).trim();
            return value.equals("max") ? Double.NaN : Double.parseDouble(value);
        } catch (IOException | NumberFormatException e) {
            return Double.NaN;
        }
    }
}
