package dev.faultline.order.trace;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/**
 * Returns the request's trace ID in {@code X-Trace-Id}, so a client (or the load generator) can
 * look the request up in Tempo. The span itself is started earlier by Spring's HTTP observation
 * filter, which runs before this one (it has a higher precedence than the default filter order).
 */
@Component
public class TraceIdResponseFilter extends OncePerRequestFilter {

    public static final String RESPONSE_HEADER = "X-Trace-Id";

    private final CurrentTrace currentTrace;

    public TraceIdResponseFilter(CurrentTrace currentTrace) {
        this.currentTrace = currentTrace;
    }

    @Override
    protected void doFilterInternal(
            HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        // Set before the chain runs: once the body is written, headers can no longer change.
        response.setHeader(RESPONSE_HEADER, currentTrace.traceId());
        chain.doFilter(request, response);
    }
}
