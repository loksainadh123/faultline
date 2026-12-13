package dev.faultline.order.api;

import dev.faultline.order.order.Order;
import dev.faultline.order.order.OrderService;
import dev.faultline.order.order.OrderService.RequestedItem;
import dev.faultline.order.trace.TraceIdFilter;
import jakarta.validation.Valid;
import java.net.URI;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestAttribute;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/orders")
public class OrderController {

    private final OrderService orderService;

    public OrderController(OrderService orderService) {
        this.orderService = orderService;
    }

    @PostMapping
    public ResponseEntity<OrderResponse> create(
            @Valid @RequestBody CreateOrderRequest request,
            @RequestAttribute(TraceIdFilter.REQUEST_ATTRIBUTE) String traceId) {
        Order order =
                orderService.create(
                        request.customerId(),
                        request.items().stream()
                                .map(i -> new RequestedItem(i.sku(), i.quantity()))
                                .toList(),
                        traceId);
        return ResponseEntity.created(URI.create("/orders/" + order.id()))
                .body(OrderResponse.from(order));
    }

    @GetMapping("/{id}")
    public OrderResponse get(@PathVariable UUID id) {
        return orderService
                .find(id)
                .map(OrderResponse::from)
                .orElseThrow(
                        () -> new ResponseStatusException(HttpStatus.NOT_FOUND, "order not found"));
    }
}
