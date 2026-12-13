package stockevents

import java.io.File
import java.time.LocalDate
import java.util.Locale
import kotlin.math.abs
import net.anzop.gather.helpers.date.getPreviousBankDay
import net.anzop.gather.model.PriceCorrection

private const val TOLERANCE = 0.01
private const val COMPANIES_FILE = "protocol/companies.yaml"

/**
 * A stock event that Alpaca has adjusted wrongly, with the last regular-hours prices it should give.
 * Only the change between the two prices is compared, so later splits do not matter.
 */
data class StockEvent(
    val ticker: String,
    val date: LocalDate,
    val description: String,
    private val priceDayBefore: Double,
    private val priceOnDate: Double,
) {
    val dayBefore: LocalDate = date.getPreviousBankDay()

    override fun toString() = "$ticker $date $description"

    fun expectedPriceDayBefore(actualPriceOnDate: Double): Double =
        priceDayBefore / priceOnDate * actualPriceOnDate

    /** Returns what to change in the corrections, or null if the price is right. */
    fun problem(alpacaPriceDayBefore: Double, alpacaPriceOnDate: Double, corrections: List<PriceCorrection>): String? {
        val correction = corrections.singleOrNull { it.ticker == ticker && it.pricesBefore == date }
        val actual = alpacaPriceDayBefore * (correction?.factor ?: 1.0)
        val expected = expectedPriceDayBefore(alpacaPriceOnDate)
        if (isClose(actual, expected)) return null

        val rightFactor = "%.5f".format(Locale.ROOT, expected / alpacaPriceDayBefore)
        val advice = when {
            correction == null ->
                "No factor is active for it in $COMPANIES_FILE. Add or uncomment this line:\n" +
                    "  - { ticker: $ticker, prices-before: $date, factor: $rightFactor }"

            isClose(alpacaPriceDayBefore, expected) ->
                "Alpaca has fixed this price. Comment out this line and run the test again:\n" +
                    "  ${correction.whereabouts()}"

            else ->
                "Alpaca has changed this price. Change the factor to $rightFactor on this line and run the test again:\n" +
                    "  ${correction.whereabouts()}"
        }

        return "\n$ticker on $dayBefore, the day before: $description\n" +
            "Price is %.2f but should be about %.2f. It is off by a factor of %.5f.\n"
                .format(Locale.ROOT, actual, expected, actual / expected) +
            advice
    }

    private fun isClose(actual: Double, expected: Double) = abs(actual / expected - 1) <= TOLERANCE

    private fun PriceCorrection.whereabouts(): String {
        val lines = File("..", COMPANIES_FILE).takeIf { it.isFile }?.readLines().orEmpty()
        val index = lines.indexOfFirst {
            !it.trimStart().startsWith("#") && "ticker: $ticker," in it && pricesBefore.toString() in it
        }
        return if (index >= 0) "$COMPANIES_FILE:${index + 1}  ${lines[index].trim()}"
        else "$COMPANIES_FILE  $ticker, prices-before $pricesBefore, factor $factor"
    }
}

val wronglyAdjustedStockEvents = listOf(
    StockEvent("JCI", LocalDate.of(2016, 10, 31), "Adient spin-off", priceDayBefore = 39.14, priceOnDate = 40.34),
    StockEvent("LEN", LocalDate.of(2017, 11, 9), "class B stock dividend", priceDayBefore = 52.71, priceOnDate = 53.95),
    StockEvent("TT", LocalDate.of(2020, 3, 2), "Ingersoll Rand spin-off", priceDayBefore = 100.11, priceOnDate = 103.32),
    StockEvent("RTX", LocalDate.of(2020, 4, 3), "Carrier and Otis spin-off", priceDayBefore = 54.13, priceOnDate = 50.19),
    StockEvent("PFE", LocalDate.of(2020, 11, 17), "Viatris spin-off", priceDayBefore = 35.44, priceOnDate = 36.04),
    StockEvent("MRK", LocalDate.of(2021, 6, 3), "Organon spin-off", priceDayBefore = 72.40, priceOnDate = 73.90),
    StockEvent("IBM", LocalDate.of(2021, 11, 4), "Kyndryl spin-off", priceDayBefore = 121.57, priceOnDate = 120.88),
    StockEvent("O", LocalDate.of(2021, 11, 15), "Orion spin-off", priceDayBefore = 70.48, priceOnDate = 71.15),
    StockEvent("BDX", LocalDate.of(2022, 4, 1), "Embecta spin-off", priceDayBefore = 204.02, priceOnDate = 206.26),
    StockEvent("DHR", LocalDate.of(2023, 10, 2), "Veralto spin-off", priceDayBefore = 220.06, priceOnDate = 213.82),
    StockEvent("MMM", LocalDate.of(2024, 4, 1), "Solventum spin-off", priceDayBefore = 88.66, priceOnDate = 94.03),
)
