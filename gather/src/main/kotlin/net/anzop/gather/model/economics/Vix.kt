package net.anzop.gather.model.economics

import java.time.LocalDate

data class Vix(
    val date: LocalDate,
    val value: Double,
    val carryForwardFrom: LocalDate? = null
) {
    val ticker = TICKER

    companion object {
        const val MEASUREMENT: String = "vix-daily"
        const val TICKER: String = "^VIX"
        const val FRED_TICKER: String = "VIXCLS"
    }
}
