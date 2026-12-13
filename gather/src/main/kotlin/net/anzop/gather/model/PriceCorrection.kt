package net.anzop.gather.model

import java.time.LocalDate
import net.anzop.gather.helpers.date.nyseTradingHours
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.model.marketData.BarData

data class PriceCorrection(
    val ticker: String,
    val pricesBefore: LocalDate,
    val factor: Double,
) {
    init {
        require(factor > 0) { "Price correction of $ticker must have a positive factor, not $factor." }
    }

    fun concerns(bar: BarData): Boolean =
        bar.ticker == ticker && bar.marketTimestamp.toLocalDate(nyseTradingHours.zoneId) < pricesBefore
}

/** The traded value stays, because it is the money that really changed hands. */
fun BarData.correctedBy(corrections: List<PriceCorrection>): BarData =
    corrections
        .filter { it.concerns(this) }
        .fold(this) { bar, correction ->
            bar.copy(
                openingPrice = bar.openingPrice * correction.factor,
                closingPrice = bar.closingPrice * correction.factor,
                highPrice = bar.highPrice * correction.factor,
                lowPrice = bar.lowPrice * correction.factor,
                volumeWeightedAvgPrice = bar.volumeWeightedAvgPrice * correction.factor,
            )
        }
