package dev.faultline.order.order;

import java.util.Collection;
import java.util.Map;
import java.util.function.Function;
import java.util.stream.Collectors;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;

@Repository
public class ProductCatalog {

    private final JdbcClient jdbc;

    public ProductCatalog(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    /** Returns the products that exist, keyed by SKU; unknown SKUs are simply absent. */
    public Map<String, Product> findBySkus(Collection<String> skus) {
        return jdbc
                .sql(
                        "SELECT sku, name, price_cents, currency FROM products"
                                + " WHERE sku = ANY(:skus)")
                .param("skus", skus.toArray(String[]::new))
                .query((rs, rowNum) ->
                        new Product(
                                rs.getString("sku"),
                                rs.getString("name"),
                                rs.getLong("price_cents"),
                                rs.getString("currency")))
                .list()
                .stream()
                .collect(Collectors.toMap(Product::sku, Function.identity()));
    }
}
