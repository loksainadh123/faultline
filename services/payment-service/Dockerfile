# syntax=docker/dockerfile:1

# --- Build stage: full JDK + Maven, discarded after the build ---
FROM eclipse-temurin:21.0.13.1_2-jdk AS build
WORKDIR /src
# Dependencies first: this layer is rebuilt only when pom.xml changes, not on every code edit.
COPY .mvn/ .mvn/
COPY mvnw pom.xml ./
RUN --mount=type=cache,target=/root/.m2 ./mvnw -B -q dependency:go-offline
COPY src/ src/
# Tests run in CI and `make test-payment`, not inside the image build.
RUN --mount=type=cache,target=/root/.m2 ./mvnw -B -q package -Dmaven.test.skip=true -Dspotless.check.skip=true \
 && java -Djarmode=tools -jar target/payment-service-*.jar extract --layers --launcher --destination /app

# --- Runtime stage: JRE only, non-root ---
FROM eclipse-temurin:21.0.13.1_2-jre
RUN groupadd --system app && useradd --system --gid app --uid 10001 app
WORKDIR /app
# One layer per Spring Boot layer, least to most frequently changed, so a code change
# only replaces the small "application" layer.
COPY --from=build /app/dependencies/ ./
COPY --from=build /app/spring-boot-loader/ ./
COPY --from=build /app/snapshot-dependencies/ ./
COPY --from=build /app/application/ ./
USER app
EXPOSE 8082
# Exec form: java is PID 1 and receives SIGTERM directly, which triggers graceful shutdown.
ENTRYPOINT ["java", "org.springframework.boot.loader.launch.JarLauncher"]
