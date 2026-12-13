package dev.faultline.order;

import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.matchesPattern;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import dev.faultline.order.support.IntegrationTest;
import dev.faultline.order.trace.TraceIdFilter;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.context.WebApplicationContext;

class OrderApiTest extends IntegrationTest {

    @Autowired WebApplicationContext context;
    @Autowired TraceIdFilter traceIdFilter;

    MockMvc mvc;

    @BeforeEach
    void setUp() {
        mvc = MockMvcBuilders.webAppContextSetup(context).addFilters(traceIdFilter).build();
    }

    @Test
    void createsOrderPricedFromTheCatalog() throws Exception {
        // The client also sends a price; it must be ignored. Catalog: SKU-0001 = 1999, SKU-0003 =
        // 1499.
        MvcResult created =
                postOrder(
                                """
                                {"customer_id": "customer-1", "items": [
                                  {"sku": "SKU-0001", "quantity": 2, "unit_price_cents": 1},
                                  {"sku": "SKU-0003", "quantity": 1}
                                ]}
                                """)
                        .andExpect(status().isCreated())
                        .andExpect(
                                header().string(
                                                "Location",
                                                matchesPattern("/orders/[0-9a-f-]{36}")))
                        .andExpect(
                                header().string(
                                                TraceIdFilter.RESPONSE_HEADER,
                                                matchesPattern("[0-9a-f]{32}")))
                        .andExpect(jsonPath("$.status").value("PENDING"))
                        .andExpect(jsonPath("$.total_cents").value(2 * 1999 + 1499))
                        .andExpect(jsonPath("$.currency").value("USD"))
                        .andExpect(jsonPath("$.items[0].unit_price_cents").value(1999))
                        .andReturn();

        mvc.perform(get(created.getResponse().getHeader("Location")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.customer_id").value("customer-1"))
                .andExpect(jsonPath("$.items.length()").value(2));
    }

    @Test
    void rejectsUnknownSku() throws Exception {
        postOrder(
                        """
                        {"customer_id": "customer-1", "items": [{"sku": "SKU-9999", "quantity": 1}]}
                        """)
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.detail", containsString("unknown SKU: SKU-9999")));
    }

    @Test
    void rejectsTheSameSkuOnTwoLines() throws Exception {
        postOrder(
                        """
                        {"customer_id": "customer-1", "items": [
                          {"sku": "SKU-0001", "quantity": 1}, {"sku": "SKU-0001", "quantity": 2}
                        ]}
                        """)
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.detail", containsString("more than once")));
    }

    @ParameterizedTest
    @ValueSource(
            strings = {
                "{\"customer_id\": \"c\", \"items\": [{\"sku\": \"SKU-0001\", \"quantity\": 0}]}",
                "{\"customer_id\": \"c\", \"items\": [{\"sku\": \"SKU-0001\", \"quantity\": 101}]}",
                "{\"customer_id\": \"c\", \"items\": [{\"sku\": \"sku lower\", \"quantity\": 1}]}",
                "{\"customer_id\": \"c\", \"items\": []}",
                "{\"customer_id\": \"\", \"items\": [{\"sku\": \"SKU-0001\", \"quantity\": 1}]}",
                "not json"
            })
    void rejectsMalformedRequests(String body) throws Exception {
        postOrder(body).andExpect(status().isBadRequest());
    }

    @Test
    void returns404ForUnknownOrder() throws Exception {
        mvc.perform(get("/orders/" + UUID.randomUUID())).andExpect(status().isNotFound());
    }

    private ResultActions postOrder(String body) throws Exception {
        return mvc.perform(post("/orders").contentType(MediaType.APPLICATION_JSON).content(body));
    }
}
