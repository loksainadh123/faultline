package dev.faultline.payment.provider;

import dev.faultline.payment.errors.PermanentException;
import java.io.IOException;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClient.RequestHeadersSpec.ConvertibleClientHttpResponse;

/**
 * Plain HTTP calls to the payment provider, no retries. {@link ProviderGateway} adds the retry and
 * the circuit breaker.
 *
 * <p>Connection failures and timeouts surface as Spring's {@code ResourceAccessException}.
 */
@Component
public class ProviderClient {

    /** The fields we read from the provider's answer; the rest is ignored. */
    record ChargeBody(String chargeId, String declineCode) {}

    private final RestClient http;

    public ProviderClient(@Qualifier("provider") RestClient http) {
        this.http = http;
    }

    public ChargeResponse charge(String idempotencyKey, ChargeRequest request) {
        return http.post()
                .uri("/charges")
                .header("Idempotency-Key", idempotencyKey)
                .contentType(MediaType.APPLICATION_JSON)
                .body(request)
                .exchange((req, res) -> interpret(res));
    }

    private static ChargeResponse interpret(ConvertibleClientHttpResponse res) throws IOException {
        HttpStatusCode status = res.getStatusCode();
        return switch (status.value()) {
            case 200 -> new ChargeResponse.Succeeded(requiredBody(res).chargeId());
            case 402 -> new ChargeResponse.Declined(requiredBody(res).declineCode());
            case 409 -> new ChargeResponse.InProgress();
            default -> {
                if (status.is5xxServerError()) {
                    throw new ProviderServerErrorException(status.value());
                }
                // 400 or 422 (key reused with a different body) mean our request is wrong.
                throw new PermanentException(
                        "payment provider rejected the charge: HTTP " + status.value());
            }
        };
    }

    private static ChargeBody requiredBody(ConvertibleClientHttpResponse res) {
        ChargeBody body = res.bodyTo(ChargeBody.class);
        if (body == null) {
            throw new PermanentException("payment provider sent an empty body");
        }
        return body;
    }
}
