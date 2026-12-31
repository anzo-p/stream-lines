package net.anzop.gather.model.marketData

import java.time.Instant

sealed class MarketData(
    open val company: String,
    open val ticker: String,
    override val marketTimestamp: Instant,
    open val regularTradingHours: Boolean
) : DatasetRow
