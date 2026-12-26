package net.anzop.gather.service

import java.time.LocalDate
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.model.IndexMember
import net.anzop.gather.model.PrevDayData
import net.anzop.gather.model.marketData.BarData
import net.anzop.gather.model.marketData.IndexSession
import net.anzop.gather.repository.influxdb.MarketDataRepository
import org.springframework.stereotype.Component

@Component
class IndexMemberCreator(
    private val marketDataRepository: MarketDataRepository
) {
    fun createIndexMember(
        bar: BarData,
        session: IndexSession,
        inclusionDate: LocalDate,
        indexValueAtInclusion: Double
    ): IndexMember =
        bar
            .also { validateIndexMember(it.ticker, inclusionDate) }
            .let {
                IndexMember(
                    ticker = it.ticker,
                    session = session,
                    indexValueWhenIntroduced = indexValueAtInclusion,
                    introductionClose = it.closingPrice,
                    prevDayData = null
                )
            }

    fun updatePrevDay(
        indexMember: IndexMember,
        prevDayDate: LocalDate,
        prevDayClosePrice: Double
    ): IndexMember =
        indexMember.copy(
            prevDayData = PrevDayData(
                date = prevDayDate,
                closePrice = prevDayClosePrice
            )
        )

    private fun validateIndexMember(ticker: String, date: LocalDate) =
        marketDataRepository
            .firstBarTime(ticker)
            ?.toLocalDate()
            ?.let { firstEntry ->
                require(firstEntry == date) {
                    "Date: $date is before ticker: $ticker gets introduced, $firstEntry would be."
                }
            }
}
