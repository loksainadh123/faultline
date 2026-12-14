package dev.faultline.payment.http;

import dev.faultline.payment.flags.FeatureFlags;
import io.micrometer.observation.ObservationRegistry;
import java.net.http.HttpClient;
import java.time.Duration;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.http.converter.json.JacksonJsonHttpMessageConverter;
import org.springframework.web.client.RestClient;
import tools.jackson.databind.json.JsonMapper;

/**
 * One RestClient per downstream service. Both have explicit timeouts: without them a hung
 * dependency would hold the Kafka consumer thread, and so the whole partition, indefinitely.
 *
 * <p>Built with RestClient.builder(), not Boot's auto-configured builder, so the observation
 * registry is set by hand: each call then gets a client span and http.client.requests metrics, and
 * sends a traceparent header.
 */
@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(ClientProperties.class)
public class HttpClientsConfig {

    @Bean
    @Qualifier("provider")
    RestClient providerRestClient(
            ClientProperties properties, JsonMapper json, ObservationRegistry observations) {
        ClientProperties.Client provider = properties.provider();
        return build(provider, provider.readTimeout(), json, observations);
    }

    /**
     * The {@code inventory_timeout_ms} flag overrides the configured read timeout. It is read once,
     * here at startup, like the setting it replaces, so it changes only through a deploy (which
     * restarts the service and records the change). The fault injector's misconfigured-timeout
     * scenario sets it to 5 ms.
     */
    @Bean
    @Qualifier("inventory")
    RestClient inventoryRestClient(
            ClientProperties properties,
            FeatureFlags flags,
            JsonMapper json,
            ObservationRegistry observations) {
        ClientProperties.Client inventory = properties.inventory();
        return build(
                inventory,
                readTimeout(inventory, flags, "inventory_timeout_ms"),
                json,
                observations);
    }

    static Duration readTimeout(ClientProperties.Client client, FeatureFlags flags, String flag) {
        long millis = flags.number(flag, -1);
        return millis > 0 ? Duration.ofMillis(millis) : client.readTimeout();
    }

    private static RestClient build(
            ClientProperties.Client client,
            Duration readTimeout,
            JsonMapper json,
            ObservationRegistry observations) {
        HttpClient httpClient =
                HttpClient.newBuilder()
                        // The JDK client defaults to HTTP/2 and, on plain http://, first sends an
                        // "Upgrade: h2c" request. Neither uvicorn nor WireMock accept that upgrade
                        // and drop the connection, so speak HTTP/1.1 from the start.
                        .version(HttpClient.Version.HTTP_1_1)
                        .connectTimeout(client.connectTimeout())
                        .build();
        JdkClientHttpRequestFactory requestFactory = new JdkClientHttpRequestFactory(httpClient);
        requestFactory.setReadTimeout(readTimeout);
        return RestClient.builder()
                .baseUrl(client.baseUrl())
                .requestFactory(requestFactory)
                .observationRegistry(observations)
                // The application's mapper, so request and response bodies are snake_case too.
                .configureMessageConverters(converters ->
                        converters.withJsonConverter(new JacksonJsonHttpMessageConverter(json)))
                .build();
    }
}
