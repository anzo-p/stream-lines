package net.anzop.gather.model

import java.time.LocalDate
import net.anzop.gather.model.marketData.IndexSession

typealias MutableIndexMembers = MutableMap<String, IndexMember>

data class PrevDayData(
    val date: LocalDate,
    val closePrice: Double,
)

data class IndexMember (
    val ticker: String,
    val session: IndexSession,
    val indexValueWhenIntroduced: Double,
    val introductionClose: Double,
    val prevDayData: PrevDayData?
)
