import org.gradle.api.tasks.testing.logging.TestExceptionFormat

plugins {
    id("org.springframework.boot") version "3.3.0"
    id("io.spring.dependency-management") version "1.1.5"
    kotlin("jvm") version "2.0.0"
    kotlin("plugin.serialization") version "2.0.0"
    kotlin("plugin.spring") version "2.0.0"
}

group = "net.anzop"
version = "1.0-SNAPSHOT"

repositories {
    mavenCentral()
}

dependencies {
    implementation(platform("io.awspring.cloud:spring-cloud-aws-dependencies:3.3.0"))
    implementation("io.awspring.cloud:spring-cloud-aws-starter-secrets-manager")
    implementation("ch.qos.logback:logback-classic")
    implementation("com.influxdb:flux-dsl:7.1.0")
    implementation("com.influxdb:influxdb-client-java:7.1.0")
    implementation("com.fasterxml.jackson.module:jackson-module-kotlin")
    implementation("org.jetbrains.kotlin:kotlin-reflect")
    implementation("org.jetbrains.kotlin:kotlin-stdlib-jdk8")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-datetime:0.6.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.0")
    implementation("org.slf4j:slf4j-api")
    implementation("org.springframework.boot:spring-boot-starter-actuator")
    implementation("org.springframework.boot:spring-boot-starter-data-jpa")
    implementation("org.springframework.boot:spring-boot-starter-logging")
    implementation("org.springframework.boot:spring-boot-starter-oauth2-resource-server")
    implementation("org.springframework.boot:spring-boot-starter-security")
    implementation("org.springframework.boot:spring-boot-starter-validation")
    implementation("org.springframework.boot:spring-boot-starter-web")
    implementation("org.springframework.boot:spring-boot-starter-webflux")
    implementation("io.github.cdimascio:java-dotenv:5.2.2")
    implementation("software.amazon.awssdk:apache-client:2.20.22")
    implementation("software.amazon.awssdk:auth:2.26.20")
    implementation("software.amazon.awssdk:dynamodb:2.26.20")
    implementation("software.amazon.awssdk:url-connection-client:2.20.22")
    testImplementation("io.mockk:mockk:1.13.4")
    testImplementation("com.networknt:json-schema-validator:1.5.9")
    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testImplementation("org.assertj:assertj-core:3.26.3")
    testImplementation("org.junit.jupiter:junit-jupiter:5.11.2")
}

// The shared dataset registry and schemas drive how gather reads and writes InfluxDB.
val protocolCompanies = rootProject.file("../protocol/companies.yaml")
val protocolSchemas = rootProject.file("../protocol/json-schema")

tasks.processResources {
    doFirst {
        check(protocolCompanies.isFile) {
            "Missing $protocolCompanies. Build gather from the repository root."
        }
        check(protocolSchemas.resolve("datasets.json").isFile) {
            "Missing $protocolSchemas. Build gather from the repository root."
        }
    }
    from(protocolCompanies) {
        into("protocol")
    }
    from(protocolSchemas) {
        include("*.json")
        into("protocol/json-schema")
    }
}

tasks.test {
    useJUnitPlatform {
        excludeTags("alpaca")
    }
}

tasks.register<Test>("alpacaPriceTest") {
    description = "Checks with Alpaca whether the price corrections in protocol/companies.yaml are still right."
    group = "verification"
    testClassesDirs = sourceSets.test.get().output.classesDirs
    classpath = sourceSets.test.get().runtimeClasspath
    useJUnitPlatform {
        includeTags("alpaca")
    }
    outputs.upToDateWhen { false }
    testLogging {
        events("passed", "failed")
        exceptionFormat = TestExceptionFormat.FULL
        showStackTraces = false
    }
}

kotlin {
    jvmToolchain(17)
}
