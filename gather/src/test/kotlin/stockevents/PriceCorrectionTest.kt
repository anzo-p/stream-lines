package stockevents

import java.time.Instant
import java.time.LocalDate
import net.anzop.gather.config.CompaniesConfig
import net.anzop.gather.model.PriceCorrection
import net.anzop.gather.model.correctedBy
import net.anzop.gather.model.marketData.BarData
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test
import org.springframework.boot.context.properties.bind.Binder
import org.springframework.boot.context.properties.source.ConfigurationPropertySources
import org.springframework.boot.env.YamlPropertySourceLoader
import org.springframework.core.io.ByteArrayResource
import org.springframework.core.io.ClassPathResource
import org.springframework.core.io.Resource

internal class PriceCorrectionTest {

    private val rtx = wronglyAdjustedStockEvents.single { it.ticker == "RTX" }
    private val rtxCorrection = PriceCorrection("RTX", LocalDate.of(2020, 4, 3), 0.31466)

    @Test
    fun `corrects all prices before the date and keeps the traded value`() {
        assertThat(bar("RTX", "2020-04-02T19:30:00Z").correctedBy(listOf(rtxCorrection))).isEqualTo(
            bar("RTX", "2020-04-02T19:30:00Z").copy(
                openingPrice = 100 * 0.31466,
                closingPrice = 101 * 0.31466,
                highPrice = 102 * 0.31466,
                lowPrice = 99 * 0.31466,
                volumeWeightedAvgPrice = 100.5 * 0.31466,
            )
        )
    }

    @Test
    fun `corrects the evening before by its New York date`() {
        val evening = bar("RTX", "2020-04-03T00:30:00Z")

        assertThat(evening.correctedBy(listOf(rtxCorrection))).isNotEqualTo(evening)
    }

    @Test
    fun `leaves later prices and other tickers alone`() {
        val later = bar("RTX", "2020-04-03T08:00:00Z")
        val other = bar("IBM", "2020-04-02T19:30:00Z")

        assertThat(later.correctedBy(listOf(rtxCorrection))).isEqualTo(later)
        assertThat(other.correctedBy(listOf(rtxCorrection))).isEqualTo(other)
    }

    @Test
    fun `accepts the wrong Alpaca price with its correction`() {
        assertThat(rtx.problem(172.02, 50.19, listOf(rtxCorrection))).isNull()
    }

    @Test
    fun `accepts a price slightly off`() {
        assertThat(rtx.problem(172.02 * 1.009, 50.19, listOf(rtxCorrection))).isNull()
        assertThat(rtx.problem(172.02 * 1.011, 50.19, listOf(rtxCorrection))).isNotNull()
    }

    @Test
    fun `says to comment out the correction once Alpaca has fixed the price`() {
        assertThat(rtx.problem(54.13, 50.19, listOf(rtxCorrection)))
            .contains("Price is 17.03 but should be about 54.13. It is off by a factor of 0.31466.")
            .contains("Alpaca has fixed this price. Comment out this line")
            .contains("protocol/companies.yaml")
            .contains("0.31466")
        assertThat(rtx.problem(54.13, 50.19, emptyList())).isNull()
    }

    @Test
    fun `says which factor is missing while the Alpaca price is wrong`() {
        assertThat(rtx.problem(172.02, 50.19, emptyList()))
            .contains("- { ticker: RTX, prices-before: 2020-04-03, factor: 0.31467 }")
    }

    @Test
    fun `says which factor to use if Alpaca changes the price to another wrong one`() {
        assertThat(rtx.problem(86.01, 50.19, listOf(rtxCorrection))).contains("Change the factor to 0.62935")
    }

    @Test
    fun `is not disturbed by a later split`() {
        assertThat(rtx.problem(172.02 / 2, 50.19 / 2, listOf(rtxCorrection))).isNull()
    }

    @Test
    fun `every correction belongs to a listed ticker and a checked stock event`() {
        val config = load(ClassPathResource("protocol/companies.yaml"))

        assertThat(config.companies.flatMap { it.securities }.map { it.ticker })
            .containsAll(config.priceCorrections.map { it.ticker })
        assertThat(wronglyAdjustedStockEvents.map { it.ticker to it.date })
            .containsAll(config.priceCorrections.map { it.ticker to it.pricesBefore })
        assertThat(config.priceCorrections.map { it.ticker to it.pricesBefore }).doesNotHaveDuplicates()
    }

    @Test
    fun `allows every correction to be commented out`() {
        val yaml = "price-corrections:\n#  - { ticker: RTX, prices-before: 2020-04-03, factor: 0.31466 }\n" +
            "companies:\n  - name: A\n    securities:\n      - ticker: A\n"

        assertThat(load(ByteArrayResource(yaml.toByteArray())).priceCorrections).isEmpty()
    }

    private fun load(yaml: Resource): CompaniesConfig =
        YamlPropertySourceLoader().load("companies", yaml)
            .let { Binder(ConfigurationPropertySources.from(it)) }
            .bindOrCreate("", CompaniesConfig::class.java)

    private fun bar(ticker: String, time: String) = BarData(
        company = ticker,
        ticker = ticker,
        marketTimestamp = Instant.parse(time),
        regularTradingHours = true,
        openingPrice = 100.0,
        closingPrice = 101.0,
        highPrice = 102.0,
        lowPrice = 99.0,
        volumeWeightedAvgPrice = 100.5,
        totalTradingValue = 1_000_000.0,
    )
}
