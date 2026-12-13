package dev.faultline.payment.support;

import com.networknt.schema.Error;
import com.networknt.schema.InputFormat;
import com.networknt.schema.Schema;
import com.networknt.schema.SchemaRegistry;
import com.networknt.schema.SpecificationVersion;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.List;

/** Loads the shared contracts (copied onto the test classpath by pom.xml) and validates JSON. */
public final class Contracts {

    private static final SchemaRegistry REGISTRY =
            SchemaRegistry.withDefaultDialect(SpecificationVersion.DRAFT_2020_12);

    private Contracts() {}

    /** Returns the validation errors; an empty list means the JSON matches the schema. */
    public static List<String> validate(String schemaFile, String json) {
        Schema schema = REGISTRY.getSchema(read("contracts/schemas/" + schemaFile));
        List<Error> errors =
                schema.validate(
                        json,
                        InputFormat.JSON,
                        // Draft 2020-12 treats "format" (uuid, date-time) as a hint by default;
                        // a contract should enforce it.
                        context ->
                                context.executionConfig(
                                        config -> config.formatAssertionsEnabled(true)));
        return errors.stream().map(Error::toString).toList();
    }

    public static String example(String exampleFile) {
        return read("contracts/examples/" + exampleFile);
    }

    private static String read(String classpathLocation) {
        try (InputStream in =
                Contracts.class.getClassLoader().getResourceAsStream(classpathLocation)) {
            if (in == null) {
                throw new IllegalStateException("not on the test classpath: " + classpathLocation);
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }
}
