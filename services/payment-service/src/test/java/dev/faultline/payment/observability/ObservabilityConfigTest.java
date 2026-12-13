package dev.faultline.payment.observability;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationPredicate;
import io.micrometer.observation.ObservationRegistry;
import org.junit.jupiter.api.Test;

class ObservabilityConfigTest {

    private final ObservationPredicate predicate =
            new ObservabilityConfig().dropParentlessJdbcObservations();

    @Test
    void dropsAQueryThatBelongsToNothing() {
        assertThat(predicate.test("jdbc.query", new Observation.Context())).isFalse();
    }

    @Test
    void keepsAQueryMadeWhileServingSomething() {
        Observation.Context context = new Observation.Context();
        context.setParentObservation(
                Observation.start("http.server.requests", ObservationRegistry.create()));

        assertThat(predicate.test("jdbc.query", context)).isTrue();
    }

    @Test
    void keepsEverythingElse() {
        assertThat(predicate.test("http.server.requests", new Observation.Context())).isTrue();
    }
}
