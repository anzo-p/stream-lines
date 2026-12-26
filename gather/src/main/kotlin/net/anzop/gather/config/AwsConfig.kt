package net.anzop.gather.config

import jakarta.validation.Valid
import jakarta.validation.constraints.NotBlank
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration
import org.springframework.validation.annotation.Validated
import software.amazon.awssdk.auth.credentials.DefaultCredentialsProvider
import software.amazon.awssdk.awscore.client.builder.AwsClientBuilder
import software.amazon.awssdk.awscore.client.builder.AwsSyncClientBuilder
import software.amazon.awssdk.http.apache.ApacheHttpClient
import software.amazon.awssdk.regions.Region
import software.amazon.awssdk.services.dynamodb.DynamoDbClient
import software.amazon.awssdk.services.s3.S3Client

@Configuration
@ConfigurationProperties(prefix = "aws")
@Validated
class AwsConfig {
    class DynamoDbProperties {
        @NotBlank
        lateinit var tableName: String
    }

    class S3Properties {
        @NotBlank
        lateinit var dataBucket: String
    }

    @NotBlank
    lateinit var region: String

    @Valid
    lateinit var dynamodb: DynamoDbProperties

    @Valid
    lateinit var s3: S3Properties

    @Bean
    fun dynamoDbClient(): DynamoDbClient = DynamoDbClient.builder().buildClient()

    @Bean
    fun s3Client(): S3Client = S3Client.builder().buildClient()

    private fun <B, C> B.buildClient(): C
        where B : AwsClientBuilder<B, C>, B : AwsSyncClientBuilder<B, C> =
        region(Region.of(region))
            .credentialsProvider(DefaultCredentialsProvider.create())
            .httpClient(ApacheHttpClient.create())
            .build()
}
