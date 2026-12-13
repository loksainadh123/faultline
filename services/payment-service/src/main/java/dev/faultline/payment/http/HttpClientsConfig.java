package dev.faultline.payment.http;

import java.net.http.HttpClient;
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
 */
@Configuration(proxyBeanMethods = false)
@EnableConfigurationProperties(ClientProperties.class)
public class HttpClientsConfig {

    @Bean
    @Qualifier("provider")
    RestClient providerRestClient(ClientProperties properties, JsonMapper json) {
        return build(properties.provider(), json);
    }

    @Bean
    @Qualifier("inventory")
    RestClient inventoryRestClient(ClientProperties properties, JsonMapper json) {
        return build(properties.inventory(), json);
    }

    private static RestClient build(ClientProperties.Client client, JsonMapper json) {
        HttpClient httpClient =
                HttpClient.newBuilder()
                        // The JDK client defaults to HTTP/2 and, on plain http://, first sends an
                        // "Upgrade: h2c" request. Neither uvicorn nor WireMock accept that upgrade
                        // and drop the connection, so speak HTTP/1.1 from the start.
                        .version(HttpClient.Version.HTTP_1_1)
                        .connectTimeout(client.connectTimeout())
                        .build();
        JdkClientHttpRequestFactory requestFactory = new JdkClientHttpRequestFactory(httpClient);
        requestFactory.setReadTimeout(client.readTimeout());
        return RestClient.builder()
                .baseUrl(client.baseUrl())
                .requestFactory(requestFactory)
                // The application's mapper, so request and response bodies are snake_case too.
                .configureMessageConverters(converters ->
                        converters.withJsonConverter(new JacksonJsonHttpMessageConverter(json)))
                .build();
    }
}
