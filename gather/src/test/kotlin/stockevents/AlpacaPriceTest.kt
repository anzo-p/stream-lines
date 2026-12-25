package stockevents

import java.net.URI
import java.time.LocalDate
import net.anzop.gather.config.AlpacaConfig
import net.anzop.gather.config.AlpacaProps
import net.anzop.gather.config.CompaniesConfig
import net.anzop.gather.dto.bars.BarsResponse
import net.anzop.gather.helpers.date.asAmericaNyToInstant
import net.anzop.gather.helpers.date.nyseTradingHours
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.helpers.date.toOffsetDateTime
import net.anzop.gather.http.client.WebClientFactory
import net.anzop.gather.http.client.WebFluxExtensions.getRequest
import net.anzop.gather.http.client.buildGetHistoricalBarsUri
import net.anzop.gather.model.Company
import net.anzop.gather.model.Security
import org.junit.jupiter.api.Tag
import org.junit.jupiter.api.TestInstance
import org.junit.jupiter.params.ParameterizedTest
import org.junit.jupiter.params.provider.MethodSource
import org.springframework.boot.context.properties.bind.Binder
import org.springframework.boot.context.properties.source.ConfigurationPropertySources
import org.springframework.boot.env.YamlPropertySourceLoader
import org.springframework.core.env.MapPropertySource
import org.springframework.core.io.ClassPathResource
import software.amazon.awssdk.services.ssm.SsmClient

/** Asks Alpaca itself, so it can run before the bars are fetched again. Run with ./gradlew alpacaPriceTest. */
@Tag("alpaca")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
internal class AlpacaPriceTest {

    private val corrections = binderOf("protocol/companies.yaml")
        .bindOrCreate("", CompaniesConfig::class.java)
        .priceCorrections

    private val alpacaProps by lazy {
        binderOf("application.yml", alpacaKeys()).bindOrCreate("alpaca", AlpacaProps::class.java)
    }

    private val alpacaWebClient by lazy { AlpacaConfig(alpacaProps, WebClientFactory()).alpacaWebClient() }

    private fun stockEvents() = wronglyAdjustedStockEvents

    @ParameterizedTest(name = "{0}")
    @MethodSource("stockEvents")
    fun `corrected price is right`(event: StockEvent) {
        val prices = lastRegularPrices(event)

        event.problem(prices.getValue(event.dayBefore), prices.getValue(event.date), corrections)
            ?.let { throw AssertionError(it) }
    }

    private fun lastRegularPrices(event: StockEvent): Map<LocalDate, Double> {
        val security = Security(event.ticker)
        val company = Company(event.ticker, listOf(security))
        val uri = buildGetHistoricalBarsUri(
            baseUrl = URI.create(alpacaProps.dailyBarsUrl),
            feed = alpacaProps.dataSource,
            symbols = listOf(event.ticker),
            timeframe = alpacaProps.barDataTimeframe,
            start = event.dayBefore.asAmericaNyToInstant().toOffsetDateTime(),
            end = event.date.plusDays(1).asAmericaNyToInstant().toOffsetDateTime(),
        )

        return alpacaWebClient.getRequest<BarsResponse>(uri)!!
            .bars
            .values
            .flatten()
            .map { it.toModel(company, security) }
            .filter { it.regularTradingHours }
            .sortedBy { it.marketTimestamp }
            .associate { it.marketTimestamp.toLocalDate(nyseTradingHours.zoneId) to it.closingPrice }
    }

    private fun alpacaKeys(): Map<String, Any> =
        SsmClient.create().use { client ->
            listOf("api-key", "api-secret").associate { name ->
                "alpaca.authentication.$name" to
                    client.getParameter { it.name("/prod/alpaca/$name").withDecryption(true) }.parameter().value()
            }
        }

    private fun binderOf(yaml: String, secret: Map<String, Any> = emptyMap()): Binder =
        (listOf(MapPropertySource("secret", secret)) + YamlPropertySourceLoader().load(yaml, ClassPathResource(yaml)))
            .let { Binder(ConfigurationPropertySources.from(it)) }
}
