package dev.faultline.order.api;

import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import java.util.List;

/** Shape-level validation only; business rules (SKU exists, ...) live in OrderService. */
public record CreateOrderRequest(
        @NotBlank @Size(max = 64) String customerId,
        @NotEmpty @Size(max = 20) List<@Valid Item> items) {

    public record Item(
            @NotBlank @Pattern(regexp = "^[A-Z0-9-]{3,32}$") String sku,
            @Min(1) @Max(100) int quantity) {}
}
