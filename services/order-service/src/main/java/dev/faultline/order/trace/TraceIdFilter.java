package dev.faultline.order.trace;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import org.slf4j.MDC;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** Gives every HTTP request a trace ID: in the logs (MDC), the request and the response. */
@Component
public class TraceIdFilter extends OncePerRequestFilter {

    // A literal, not TraceIdFilter.class.getName(): it is used in an annotation, which only
    // accepts compile-time constants.
    public static final String REQUEST_ATTRIBUTE = "faultline.traceId";
    public static final String RESPONSE_HEADER = "X-Trace-Id";

    @Override
    protected void doFilterInternal(
            HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws ServletException, IOException {
        String traceId = TraceIds.newTraceId();
        request.setAttribute(REQUEST_ATTRIBUTE, traceId);
        response.setHeader(RESPONSE_HEADER, traceId);
        MDC.put(TraceIds.MDC_KEY, traceId);
        try {
            chain.doFilter(request, response);
        } finally {
            // Threads are pooled: without this, the next request on this thread
            // would log with the wrong trace ID.
            MDC.remove(TraceIds.MDC_KEY);
        }
    }
}
