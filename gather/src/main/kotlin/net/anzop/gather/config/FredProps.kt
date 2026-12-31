package net.anzop.gather.config

import jakarta.validation.constraints.Min
import jakarta.validation.constraints.NotBlank
import jakarta.validation.constraints.NotNull
import java.time.LocalDate
import net.anzop.gather.http.client.WebClientFactory
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.context.annotation.Bean
import org.springframework.context.annotation.Configuration
import org.springframework.stereotype.Component
import org.springframework.validation.annotation.Validated
import org.springframework.web.reactive.function.client.WebClient

@Component
@ConfigurationProperties(prefix = "fred")
@Validated
class FredProps {
    class Authentication {
        var apiKey: String = ""
    }

    var authentication: Authentication = Authentication()

    @NotNull
    lateinit var earliestHistoricalDate: LocalDate

    @Min(1)
    var maxCallsPerMinute: Int = 1

    @NotBlank
    lateinit var observationsUrl: String
}

@Configuration
class FredConfig(
    private val factory: WebClientFactory,
) {

    @Bean(name = ["fredWebClient"])
    fun fredWebClient(): WebClient =
        factory.builder()
            .codecs { it.defaultCodecs().maxInMemorySize(MAX_RESPONSE_BYTES) }
            .build()

    private companion object {
        // One response holds a series' whole history: about 275 KB since 2016, over the default 256 KB.
        // FRED sends at most 100,000 observations in a response, about 10 MB.
        const val MAX_RESPONSE_BYTES = 16 * 1024 * 1024
    }
}
