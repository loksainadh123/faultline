package dev.faultline.order.order;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Timestamp;
import java.time.Instant;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

/** Plain SQL through JdbcClient: every statement that touches the database is visible here. */
@Repository
public class OrderRepository {

    private final JdbcClient jdbc;

    public OrderRepository(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    public void insert(Order order) {
        jdbc.sql(
                        """
                        INSERT INTO orders (id, customer_id, status, total_cents, currency,
                                            failure_reason, created_at, updated_at)
                        VALUES (:id, :customerId, :status, :totalCents, :currency,
                                :failureReason, :createdAt, :updatedAt)
                        """)
                .param("id", order.id())
                .param("customerId", order.customerId())
                .param("status", order.status().name())
                .param("totalCents", order.totalCents())
                .param("currency", order.currency())
                .param("failureReason", order.failureReason())
                .param("createdAt", Timestamp.from(order.createdAt()))
                .param("updatedAt", Timestamp.from(order.updatedAt()))
                .update();
        for (Order.Line line : order.lines()) {
            jdbc.sql(
                            """
                            INSERT INTO order_items (order_id, line_no, sku, quantity, unit_price_cents)
                            VALUES (:orderId, :lineNo, :sku, :quantity, :unitPriceCents)
                            """)
                    .param("orderId", order.id())
                    .param("lineNo", line.lineNo())
                    .param("sku", line.sku())
                    .param("quantity", line.quantity())
                    .param("unitPriceCents", line.unitPriceCents())
                    .update();
        }
    }

    public Optional<Order> findById(UUID id) {
        List<Order.Line> lines =
                jdbc.sql(
                                """
                                SELECT line_no, sku, quantity, unit_price_cents FROM order_items
                                WHERE order_id = :id ORDER BY line_no
                                """)
                        .param("id", id)
                        .query((rs, rowNum) ->
                                new Order.Line(
                                        rs.getInt("line_no"),
                                        rs.getString("sku"),
                                        rs.getInt("quantity"),
                                        rs.getLong("unit_price_cents")))
                        .list();
        return jdbc.sql("SELECT * FROM orders WHERE id = :id")
                .param("id", id)
                .query((rs, rowNum) -> mapOrder(rs, lines))
                .optional();
    }

    /**
     * Moves a PENDING order to its final status. The {@code status = 'PENDING'} condition makes
     * this idempotent and order-independent: a duplicate or late payment event updates 0 rows
     * instead of overwriting the first final status.
     *
     * @return true if this call changed the order
     */
    public boolean completePending(
            UUID id, OrderStatus finalStatus, String failureReason, Instant at) {
        int updated =
                jdbc.sql(
                                """
                                UPDATE orders
                                SET status = :status, failure_reason = :reason, updated_at = :at
                                WHERE id = :id AND status = 'PENDING'
                                """)
                        .param("status", finalStatus.name())
                        .param("reason", failureReason)
                        .param("at", Timestamp.from(at))
                        .param("id", id)
                        .update();
        return updated == 1;
    }

    private static Order mapOrder(ResultSet rs, List<Order.Line> lines) throws SQLException {
        return new Order(
                rs.getObject("id", UUID.class),
                rs.getString("customer_id"),
                OrderStatus.valueOf(rs.getString("status")),
                rs.getLong("total_cents"),
                rs.getString("currency"),
                rs.getString("failure_reason"),
                rs.getTimestamp("created_at").toInstant(),
                rs.getTimestamp("updated_at").toInstant(),
                lines);
    }
}
