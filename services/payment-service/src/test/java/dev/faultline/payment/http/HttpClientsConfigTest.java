package dev.faultline.payment.http;

import static org.assertj.core.api.Assertions.assertThat;

import dev.faultline.payment.flags.FeatureFlags;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.databind.json.JsonMapper;

class HttpClientsConfigTest {

    private static final ClientProperties.Client INVENTORY =
            new ClientProperties.Client(
                    URI.create("http://inventory"), Duration.ofSeconds(1), Duration.ofSeconds(2));

    @TempDir Path dir;

    private FeatureFlags flags(String json) throws Exception {
        Path file = dir.resolve("flags.json");
        Files.writeString(file, json);
        return new FeatureFlags(file, JsonMapper.builder().build());
    }

    @Test
    void theConfiguredReadTimeoutAppliesWithoutTheFlag() throws Exception {
        assertThat(HttpClientsConfig.readTimeout(INVENTORY, flags("{}"), "inventory_timeout_ms"))
                .isEqualTo(Duration.ofSeconds(2));
    }

    @Test
    void theFlagOverridesTheReadTimeout() throws Exception {
        FeatureFlags flags = flags("{\"inventory_timeout_ms\": 5}");
        assertThat(HttpClientsConfig.readTimeout(INVENTORY, flags, "inventory_timeout_ms"))
                .isEqualTo(Duration.ofMillis(5));
    }

    @Test
    void aZeroFlagIsIgnored() throws Exception {
        FeatureFlags flags = flags("{\"inventory_timeout_ms\": 0}");
        assertThat(HttpClientsConfig.readTimeout(INVENTORY, flags, "inventory_timeout_ms"))
                .isEqualTo(Duration.ofSeconds(2));
    }
}
