package net.anzop.gather.model.economics

import java.time.Instant
import net.anzop.gather.model.marketData.DatasetRow

/** A daily value of a FRED series: a row of economic-series-daily. */
data class EconomicObservation(
    override val marketTimestamp: Instant,
    val seriesId: String,
    val value: Double,
    val carriedForwardDays: Int,
) : DatasetRow
