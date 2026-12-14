package dev.faultline.payment.flags;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Feature flags from a JSON object file, e.g. {@code {"some_flag": true, "some_limit_ms": 5}}. The
 * fault injector writes it at runtime and {@code scripts/deploy.sh --flag} before a restart; the
 * file is re-read within a second of a change, so a flag can switch a fault on without a restart.
 *
 * <p>A missing file means no flags set. A file that can't be parsed keeps the last good values:
 * broken input must not switch a fault on or off by accident. The log says how many flags are set,
 * never which: a log line naming the fault would give away the cause that the incident agent is
 * supposed to find from the symptoms.
 */
@Component
public class FeatureFlags {

    private static final Logger log = LoggerFactory.getLogger(FeatureFlags.class);

    /** Stands for "no file": never equal to a real file's version. */
    private static final FileVersion ABSENT = new FileVersion(-1, -1);

    private final Path file;
    private final JsonMapper json;
    private volatile Map<String, JsonNode> values = Map.of();
    private FileVersion loaded = ABSENT;

    public FeatureFlags(@Value("${faultline.flags.file}") Path file, JsonMapper json) {
        this.file = file;
        this.json = json;
        reload();
    }

    /** True only when the flag is set to JSON {@code true}. */
    public boolean isOn(String name) {
        JsonNode value = values.get(name);
        return value != null && value.isBoolean() && value.booleanValue();
    }

    /**
     * The flag's whole-number value, or {@code fallback} when it is unset or not a whole number.
     */
    public long number(String name, long fallback) {
        JsonNode value = values.get(name);
        return value != null && value.isIntegralNumber() && value.canConvertToLong()
                ? value.longValue()
                : fallback;
    }

    /**
     * Re-reads the file if it changed. Runs every second; tests call it to apply a change at once.
     */
    // Polling the modification time is simpler and more portable than a WatchService, which
    // doesn't see changes made outside the Docker VM on every kind of bind mount.
    @Scheduled(fixedDelayString = "${faultline.flags.reload-interval:PT1S}")
    public synchronized void reload() {
        FileVersion current;
        try {
            current = FileVersion.of(file);
        } catch (IOException e) {
            return; // can't tell whether it changed: keep what we have and try again next time
        }
        if (current.equals(loaded)) {
            return;
        }
        loaded = current; // also when unreadable below, so a broken file is reported once
        if (current.equals(ABSENT)) {
            values = Map.of();
            log.info("feature flags file absent, no flags set");
            return;
        }
        try {
            JsonNode root = json.readTree(Files.readString(file));
            if (!root.isObject()) {
                log.warn("feature flags file is not a JSON object, keeping the previous flags");
                return;
            }
            Map<String, JsonNode> read = new HashMap<>();
            root.properties().forEach(entry -> read.put(entry.getKey(), entry.getValue()));
            values = Map.copyOf(read);
            log.info("feature flags reloaded, {} set", values.size());
        } catch (IOException | JacksonException e) {
            log.warn("feature flags file unreadable, keeping the previous flags: {}", e.toString());
        }
    }

    /** One version of the file: the injector replaces it, which changes the time or the size. */
    private record FileVersion(long modifiedNanos, long size) {
        static FileVersion of(Path file) throws IOException {
            try {
                BasicFileAttributes attrs = Files.readAttributes(file, BasicFileAttributes.class);
                return new FileVersion(
                        attrs.lastModifiedTime().to(TimeUnit.NANOSECONDS), attrs.size());
            } catch (NoSuchFileException e) {
                return ABSENT;
            }
        }
    }
}
