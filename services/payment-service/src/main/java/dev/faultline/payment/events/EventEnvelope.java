package dev.faultline.payment.events;

import java.time.Instant;
import java.util.UUID;

/**
 * Fields shared by every event (see contracts/README.md). Serialized in snake_case by the
 * application's JSON mapper, for example {@code eventId} becomes {@code event_id}.
 */
public record EventEnvelope<T>(
        UUID eventId,
        String eventType,
        Instant occurredAt,
        String traceId,
        int schemaVersion,
        T payload) {}
