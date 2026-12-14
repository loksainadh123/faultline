package dev.faultline.payment.flags;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.FileTime;
import java.time.Instant;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.databind.json.JsonMapper;

class FeatureFlagsTest {

    @TempDir Path dir;

    private Path file() {
        return dir.resolve("payment-service.json");
    }

    private FeatureFlags flags() {
        return new FeatureFlags(file(), JsonMapper.builder().build());
    }

    /**
     * Replaces the file the way the fault injector does (write elsewhere, then rename), and moves
     * its time forward so that a rewrite within the clock's resolution still counts as a change.
     */
    private void write(String content) throws Exception {
        Path tmp = dir.resolve("tmp.json");
        Files.writeString(tmp, content);
        Instant next =
                Files.exists(file())
                        ? Files.getLastModifiedTime(file()).toInstant().plusSeconds(1)
                        : Instant.now();
        Files.setLastModifiedTime(tmp, FileTime.from(next));
        Files.move(
                tmp, file(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE);
    }

    @Test
    void withoutAFileNoFlagIsSet() {
        FeatureFlags flags = flags();

        assertThat(flags.isOn("anything")).isFalse();
        assertThat(flags.number("anything", 7)).isEqualTo(7);
    }

    @Test
    void readsBooleansAndWholeNumbersAtStartup() throws Exception {
        write("{\"broken\": true, \"off\": false, \"limit_ms\": 5}");

        FeatureFlags flags = flags();

        assertThat(flags.isOn("broken")).isTrue();
        assertThat(flags.isOn("off")).isFalse();
        assertThat(flags.number("limit_ms", 1000)).isEqualTo(5);
    }

    @Test
    void aValueOfTheWrongTypeCountsAsUnset() throws Exception {
        write("{\"broken\": \"true\", \"limit_ms\": 2.5, \"other\": true}");

        FeatureFlags flags = flags();

        assertThat(flags.isOn("broken")).isFalse();
        assertThat(flags.number("limit_ms", 1000)).isEqualTo(1000);
        assertThat(flags.number("other", 1000)).isEqualTo(1000);
    }

    @Test
    void picksUpAChangeWithoutARestart() throws Exception {
        FeatureFlags flags = flags();

        write("{\"broken\": true}");
        flags.reload();
        assertThat(flags.isOn("broken")).isTrue();

        write("{}");
        flags.reload();
        assertThat(flags.isOn("broken")).isFalse();
    }

    @Test
    void aRemovedFileClearsTheFlags() throws Exception {
        write("{\"broken\": true}");
        FeatureFlags flags = flags();

        Files.delete(file());
        flags.reload();

        assertThat(flags.isOn("broken")).isFalse();
    }

    @Test
    void aBrokenFileKeepsTheLastGoodFlags() throws Exception {
        write("{\"broken\": true}");
        FeatureFlags flags = flags();

        write("{\"broken\": tr");
        flags.reload();
        assertThat(flags.isOn("broken")).isTrue();

        write("[\"broken\"]");
        flags.reload();
        assertThat(flags.isOn("broken")).isTrue();
    }

    @Test
    void aFixedFileIsReadAgainAfterABrokenOne() throws Exception {
        write("{\"broken\": true}");
        FeatureFlags flags = flags();
        write("not json");
        flags.reload();

        write("{\"broken\": false}");
        flags.reload();

        assertThat(flags.isOn("broken")).isFalse();
    }
}
