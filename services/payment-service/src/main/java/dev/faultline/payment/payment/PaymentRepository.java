package dev.faultline.payment.payment;

import java.sql.Timestamp;
import java.time.Instant;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

@Repository
public class PaymentRepository {

    private final JdbcClient jdbc;

    public PaymentRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    public boolean exists(UUID orderId) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM payments WHERE order_id = :orderId)")
                .param("orderId", orderId)
                .query(Boolean.class)
                .single();
    }

    /**
     * Inserts the payment unless the order already has one. Returns false in that case, which
     * happens only if two consumers raced past the Redis lock.
     */
    public boolean insertIfAbsent(Payment p) {
        int inserted =
                jdbc.sql(
                                """
                                INSERT INTO payments (id, order_id, status, amount_cents, currency,
                                    provider_charge_id, failure_reason, failure_detail, created_at)
                                VALUES (:id, :orderId, :status, :amountCents, :currency,
                                    :providerChargeId, :failureReason, :failureDetail, :createdAt)
                                ON CONFLICT (order_id) DO NOTHING
                                """)
                        .param("id", p.id())
                        .param("orderId", p.orderId())
                        .param("status", p.status().name())
                        .param("amountCents", p.amountCents())
                        .param("currency", p.currency())
                        .param("providerChargeId", p.providerChargeId())
                        .param(
                                "failureReason",
                                p.failureReason() == null ? null : p.failureReason().name())
                        .param("failureDetail", p.failureDetail())
                        .param("createdAt", Timestamp.from(p.createdAt()))
                        .update();
        return inserted == 1;
    }

    /**
     * Records that a charge request for this order is about to be sent. Runs in its own
     * auto-committed statement, so it is durable before the request leaves the process.
     */
    public void markChargeSent(UUID orderId, Instant at) {
        jdbc.sql(
                        """
                        INSERT INTO charge_attempts (order_id, first_attempt_at)
                        VALUES (:orderId, :at)
                        ON CONFLICT (order_id) DO NOTHING
                        """)
                .param("orderId", orderId)
                .param("at", Timestamp.from(at))
                .update();
    }

    public boolean wasChargeSent(UUID orderId) {
        return jdbc.sql("SELECT EXISTS (SELECT 1 FROM charge_attempts WHERE order_id = :orderId)")
                .param("orderId", orderId)
                .query(Boolean.class)
                .single();
    }
}
