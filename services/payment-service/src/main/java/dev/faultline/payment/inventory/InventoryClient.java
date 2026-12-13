package dev.faultline.payment.inventory;

import dev.faultline.payment.errors.PermanentException;
import dev.faultline.payment.errors.TransientException;
import dev.faultline.payment.orders.OrderCreated;
import java.util.List;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;

/**
 * Reserves stock in inventory-service before the customer is charged, so we never take money for
 * goods we can't ship.
 *
 * <p>The reservation is idempotent on order_id in inventory-service, so calling it again for a
 * redelivered event is safe. inventory-service later commits or releases the reservation when it
 * sees PaymentSucceeded or PaymentFailed.
 */
@Component
public class InventoryClient {

    public enum Reservation {
        RESERVED,
        OUT_OF_STOCK
    }

    record ReservationRequest(UUID orderId, List<Line> items) {
        record Line(String sku, int quantity) {}
    }

    private final RestClient http;

    public InventoryClient(@Qualifier("inventory") RestClient http) {
        this.http = http;
    }

    public Reservation reserve(OrderCreated order) {
        ReservationRequest request =
                new ReservationRequest(
                        order.orderId(),
                        order.items().stream()
                                .map(i -> new ReservationRequest.Line(i.sku(), i.quantity()))
                                .toList());
        try {
            return http.post()
                    .uri("/reservations")
                    .contentType(MediaType.APPLICATION_JSON)
                    .body(request)
                    .exchange((req, res) -> interpret(res.getStatusCode()));
        } catch (ResourceAccessException e) {
            // Connection refused or timed out. No circuit breaker here: the Kafka redelivery
            // backoff already keeps us from hammering a struggling inventory-service.
            throw new TransientException("inventory-service unreachable", e);
        }
    }

    private static Reservation interpret(HttpStatusCode status) {
        if (status.value() == 200 || status.value() == 201) {
            return Reservation.RESERVED;
        }
        if (status.value() == 409) {
            return Reservation.OUT_OF_STOCK;
        }
        if (status.is5xxServerError() || status.value() == 429) {
            throw new TransientException("inventory-service answered HTTP " + status.value());
        }
        // Any other 4xx means our request is wrong (for example an unknown SKU): a bug that
        // retrying can't fix.
        throw new PermanentException(
                "inventory-service rejected the reservation: HTTP " + status.value());
    }
}
