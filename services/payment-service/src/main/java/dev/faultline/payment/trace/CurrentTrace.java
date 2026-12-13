package dev.faultline.payment.trace;

import io.micrometer.tracing.Span;
import io.micrometer.tracing.Tracer;
import io.micrometer.tracing.propagation.Propagator;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.stereotype.Component;

/**
 * The trace the current thread is working in, as OpenTelemetry (through Micrometer Tracing) sees
 * it. Used to stamp events with their trace ID and to carry the trace across the outbox.
 */
@Component
public class CurrentTrace {

    private final Tracer tracer;
    private final Propagator propagator;

    public CurrentTrace(Tracer tracer, Propagator propagator) {
        this.tracer = tracer;
        this.propagator = propagator;
    }

    /**
     * The current trace ID. Every event must carry one (see contracts/), so when there is no span,
     * for example with tracing switched off, a fresh random ID keeps the event valid.
     */
    public String traceId() {
        Span span = tracer.currentSpan();
        if (span != null && TraceIds.isValid(span.context().traceId())) {
            return span.context().traceId();
        }
        return TraceIds.newTraceId();
    }

    /**
     * The headers that would continue the current trace in another process (W3C {@code
     * traceparent}, plus {@code tracestate} when present). Empty when there is no span.
     */
    public Map<String, String> propagationHeaders() {
        Span span = tracer.currentSpan();
        Map<String, String> headers = new LinkedHashMap<>();
        if (span != null) {
            propagator.inject(span.context(), headers, Map::put);
        }
        return headers;
    }
}
