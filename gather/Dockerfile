# Build from the repository root, which also holds protocol:
#   docker build -f gather/Dockerfile .
FROM gradle:8.14.3-jdk17 AS build

WORKDIR /app/gather

COPY gather/build.gradle.kts gather/settings.gradle.kts gather/gradle.properties ./
COPY gather/gradle ./gradle
COPY gather/gradlew ./
COPY gather/src ./src
COPY protocol/companies.yaml /app/protocol/companies.yaml
COPY protocol/datasets /app/protocol/datasets

RUN ./gradlew bootJar --no-daemon

FROM eclipse-temurin:17-jre

WORKDIR /app

# safely curl service in private subnet
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=build /app/gather/build/libs/*.jar app.jar

EXPOSE 8080

ENTRYPOINT ["java", "-jar", "/app/app.jar"]
