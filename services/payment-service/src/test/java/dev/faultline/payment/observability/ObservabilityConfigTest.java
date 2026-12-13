package dev.faultline.payment.observability;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.observation.Observation;
import io.micrometer.observation.ObservationPredicate;
import io.micrometer.observation.ObservationRegistry;
import org.junit.jupiter.api.Test;
import org.springframework.http.server.observation.ServerRequestObservationContext;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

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

    private final ObservationPredicate requests =
            new ObservabilityConfig().dropHealthChecksAndScrapes();

    @Test
    void dropsHealthChecksAndScrapes() {
        for (String path : new String[] {"/health/ready", "/health/live", "/actuator/prometheus"}) {
            assertThat(requests.test("http.server.requests", requestTo(path))).as(path).isFalse();
        }
    }

    @Test
    void keepsRealRequests() {
        assertThat(requests.test("http.server.requests", requestTo("/orders"))).isTrue();
        assertThat(requests.test("http.server.requests", requestTo("/healthy-looking"))).isTrue();
    }

    private static ServerRequestObservationContext requestTo(String path) {
        return new ServerRequestObservationContext(
                new MockHttpServletRequest("GET", path), new MockHttpServletResponse());
    }
}
