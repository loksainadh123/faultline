package dev.faultline.order.trace;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.HashSet;
import java.util.Set;
import org.junit.jupiter.api.Test;

class TraceIdsTest {

    @Test
    void generatesValidAndDistinctIds() {
        Set<String> ids = new HashSet<>();
        for (int i = 0; i < 1000; i++) {
            String id = TraceIds.newTraceId();
            assertThat(TraceIds.isValid(id)).as(id).isTrue();
            ids.add(id);
        }
        assertThat(ids).hasSize(1000);
    }

    @Test
    void rejectsInvalidIds() {
        assertThat(TraceIds.isValid(null)).isFalse();
        assertThat(TraceIds.isValid("0".repeat(32))).as("all zeros is invalid in W3C").isFalse();
        assertThat(TraceIds.isValid("4BF92F3577B34DA6A3CE929D0E0E4736")).as("uppercase").isFalse();
        assertThat(TraceIds.isValid("4bf92f3577b34da6")).as("too short").isFalse();
    }
}
