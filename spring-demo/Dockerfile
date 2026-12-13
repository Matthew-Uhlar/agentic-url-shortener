# Build with the repository root as context. Only the replay inputs reach the builder.
FROM maven:3.9-eclipse-temurin-21 AS build
RUN apt-get update && apt-get install -y --no-install-recommends git python3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /source
COPY scenarios/analytics-v2/build.py scenarios/analytics-v2/analytics.patch scenarios/analytics-v2/expiry-test.patch scenarios/analytics-v2/
COPY scenarios/greenfield-shortener-core/replay/tasks/ scenarios/greenfield-shortener-core/replay/tasks/
COPY scenarios/brownfield-click-analytics/replay/tasks/ scenarios/brownfield-click-analytics/replay/tasks/
COPY scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/tasks/ scenarios/ambiguous-safer-links/replay/answers/policy-and-expiry/tasks/
COPY docs/evidence/scenarios-observed/ docs/evidence/scenarios-observed/
COPY docs/shortener/API-CONTRACT.md docs/shortener/
RUN python3 -B scenarios/analytics-v2/build.py policy-and-expiry /build \
    && mvn -B --no-transfer-progress -f /build/shortener/pom.xml -DskipTests package

FROM eclipse-temurin:21-jre-jammy
# Refresh runtime packages even when the base tag still contains an older glibc.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends curl libc-bin libc6 locales \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge 2.35-0ubuntu3.19 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /service
COPY --from=build /build/shortener/target/shortener-0.1.0-SNAPSHOT.jar app.jar
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/bin/sh", "-ec", "password=$(cat /run/shortener-key/password); test -n \"$password\"; export SHORTENER_DB_PASSWORD=\"$password\"; exec java -jar app.jar"]
