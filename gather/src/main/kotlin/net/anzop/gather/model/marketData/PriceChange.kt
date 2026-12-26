package net.anzop.gather.model.marketData

import java.time.Instant

data class PriceChange(
    override val company: String,
    override val ticker: String,
    override val marketTimestamp: Instant,
    override val regularTradingHours: Boolean,
    val priceChangeOpen: Double,
    val priceChangeClose: Double,
    val priceChangeHigh: Double,
    val priceChangeLow: Double,
    val priceChangeAvg: Double,
    val prevPriceChangeClose: Double,
    val totalTradingValue: Double,
    val weightInEqualIndex: Double,
    val weightInCapIndex: Double,
) : MarketData(company, ticker, marketTimestamp, regularTradingHours)

fun equalWeights(membersWithPreviousDay: Collection<String>): Map<String, Double> =
    membersWithPreviousDay.associateWith { 1.0 / membersWithPreviousDay.size }

fun capWeights(marketCapsAtPreviousClose: Map<String, Double>): Map<String, Double> {
    val total = marketCapsAtPreviousClose.values.sum()
    return marketCapsAtPreviousClose.mapValues { (_, marketCap) -> marketCap / total }
}

/**
 * Moves the previous index close by the members' changes since their previous close, each weighted by [weightOf].
 * On the index's first day no member has a previous close, so every member counts the same.
 */
fun Collection<PriceChange>.rebalancedIndex(previousIndexClose: Double, weightOf: (PriceChange) -> Double): PriceChange {
    require(isNotEmpty()) { "An index row needs at least one member row" }
    val weighted = filter { weightOf(it) > 0.0 }

    fun moved(price: (PriceChange) -> Double): Double =
        previousIndexClose *
            if (weighted.isEmpty()) map { price(it) / it.prevPriceChangeClose }.average()
            else weighted.sumOf { weightOf(it) * price(it) / it.prevPriceChangeClose }

    return first().copy(
        priceChangeOpen = moved { it.priceChangeOpen },
        priceChangeClose = moved { it.priceChangeClose },
        priceChangeHigh = moved { it.priceChangeHigh },
        priceChangeLow = moved { it.priceChangeLow },
        priceChangeAvg = moved { it.priceChangeAvg },
        prevPriceChangeClose = previousIndexClose,
        totalTradingValue = sumOf { it.totalTradingValue },
        weightInEqualIndex = 1.0,
        weightInCapIndex = 1.0,
    )
}
