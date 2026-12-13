package net.anzop.gather.config

import com.influxdb.client.InfluxDBClient
import com.influxdb.client.InfluxDBClientFactory
import com.influxdb.client.InfluxDBClientOptions
import com.influxdb.client.WriteApi
import jakarta.validation.constraints.NotBlank
import java.time.Duration
import okhttp3.OkHttpClient
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration
import org.springframework.validation.annotation.Validated

@Configuration
@ConfigurationProperties(prefix = "influxdb")
@Validated
class InfluxDBConfig {

    var token: String = ""

    @NotBlank
    lateinit var url: String

    @NotBlank
    lateinit var organization: String

    @NotBlank
    lateinit var bucket: String

    @Bean
    fun influxDBClient(): InfluxDBClient =
        createClient()

    @Bean
    fun influxDBAsyncWriter(): WriteApi =
        createClient().writeApi

    private fun createClient(): InfluxDBClient =
        InfluxDBClientFactory.create(
            InfluxDBClientOptions.builder()
                .url(url)
                .authenticateToken(token.toCharArray())
                .org(organization)
                .bucket(bucket)
                .okHttpClient(OkHttpClient.Builder().readTimeout(READ_TIMEOUT))
                .build()
        )

    private companion object {
        val READ_TIMEOUT: Duration = Duration.ofMinutes(2)
    }
}
