package dev.faultline.payment.outbox;

import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.json.JsonMapper;

@Repository
public class OutboxRepository {

    /**
     * A row the relay still has to publish. {@code traceHeaders} are the propagation headers of the
     * trace that wrote it (empty for rows from before tracing).
     */
    public record PendingMessage(
            long id, String topic, String key, String payload, Map<String, String> traceHeaders) {}

    private static final TypeReference<Map<String, String>> HEADERS = new TypeReference<>() {};

    private final JdbcClient jdbc;
    private final JsonMapper json;

    public OutboxRepository(JdbcClient jdbc, JsonMapper json) {
        this.jdbc = jdbc;
        this.json = json;
    }

    /** Must run inside the caller's transaction, next to the business write it describes. */
    public void add(
            UUID eventId,
            String topic,
            String key,
            String payloadJson,
            Map<String, String> traceHeaders,
            Instant createdAt) {
        jdbc.sql(
                        """
                        INSERT INTO outbox
                            (event_id, topic, message_key, payload, trace_headers, created_at)
                        VALUES (:eventId, :topic, :key, CAST(:payload AS jsonb),
                                CAST(:traceHeaders AS jsonb), :createdAt)
                        """)
                .param("eventId", eventId)
                .param("topic", topic)
                .param("key", key)
                .param("payload", payloadJson)
                .param("traceHeaders", json.writeValueAsString(traceHeaders))
                .param("createdAt", Timestamp.from(createdAt))
                .update();
    }

    /**
     * Locks the oldest unpublished rows for the current transaction. SKIP LOCKED makes several
     * relay instances safe: each one skips rows another instance has already locked instead of
     * waiting for them or publishing them twice.
     */
    public List<PendingMessage> lockPending(int limit) {
        return jdbc.sql(
                        """
                        SELECT id, topic, message_key, payload::text AS payload,
                               trace_headers::text AS trace_headers
                        FROM outbox
                        WHERE published_at IS NULL
                        ORDER BY id
                        LIMIT :limit
                        FOR UPDATE SKIP LOCKED
                        """)
                .param("limit", limit)
                .query((rs, rowNum) ->
                        new PendingMessage(
                                rs.getLong("id"),
                                rs.getString("topic"),
                                rs.getString("message_key"),
                                rs.getString("payload"),
                                json.readValue(rs.getString("trace_headers"), HEADERS)))
                .list();
    }

    public void markPublished(long id, Instant at) {
        jdbc.sql("UPDATE outbox SET published_at = :at WHERE id = :id")
                .param("at", Timestamp.from(at))
                .param("id", id)
                .update();
    }

    /** Published rows are kept for a while for debugging, then removed so the table stays small. */
    public int deletePublishedBefore(Instant cutoff) {
        return jdbc.sql("DELETE FROM outbox WHERE published_at < :cutoff")
                .param("cutoff", Timestamp.from(cutoff))
                .update();
    }
}
