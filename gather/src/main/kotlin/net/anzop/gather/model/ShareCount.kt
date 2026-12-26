package net.anzop.gather.model

import java.time.LocalDate

data class ShareCount(
    val ticker: String,
    val fiscalDateEnding: LocalDate,
    val commonStockSharesOutstanding: Double,
)
