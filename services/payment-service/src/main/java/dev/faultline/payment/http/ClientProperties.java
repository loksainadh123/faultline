package dev.faultline.payment.http;

import java.net.URI;
import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;

/** Where the downstream HTTP services are, and how long to wait for them. */
@ConfigurationProperties("clients")
public record ClientProperties(Client provider, Client inventory) {

    public record Client(URI baseUrl, Duration connectTimeout, Duration readTimeout) {}
}
