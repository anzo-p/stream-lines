package model

import java.time.Instant
import net.anzop.gather.model.marketData.PriceChange
import net.anzop.gather.model.marketData.dailyRebalancedIndex
import org.assertj.core.api.Assertions.assertThat
import org.assertj.core.api.Assertions.assertThatThrownBy
import org.assertj.core.api.Assertions.within
import org.junit.jupiter.api.Test

internal class DailyRebalancedIndexTest {
    private fun member(ticker: String, previous: Double, avg: Double, open: Double = avg) =
        PriceChange(
            company = ticker,
            ticker = ticker,
            marketTimestamp = Instant.parse("2026-11-05T00:00:00Z"),
            regularTradingHours = true,
            priceChangeOpen = open,
            priceChangeClose = avg,
            priceChangeHigh = avg,
            priceChangeLow = avg,
            priceChangeAvg = avg,
            prevPriceChangeAvg = previous,
            totalTradingValue = 1_000.0,
        )

    @Test
    fun everyMemberWeighsTheSameWhateverItsLevel() {
        val winner = member("WIN", previous = 2.0, avg = 2.2, open = 2.1)
        val laggard = member("LAG", previous = 1.0, avg = 0.9, open = 1.0)

        val index = listOf(winner, laggard).dailyRebalancedIndex(previousIndexValue = 8.0)

        assertThat(index.prevPriceChangeAvg).isEqualTo(8.0)
        assertThat(index.priceChangeAvg).isCloseTo(8.0, within(1e-12))
        assertThat(index.priceChangeOpen).isCloseTo(8.0 * (1.05 + 1.0) / 2, within(1e-12))
        assertThat(index.totalTradingValue).isEqualTo(2_000.0)
    }

    @Test
    fun needsMemberRows() {
        assertThatThrownBy { emptyList<PriceChange>().dailyRebalancedIndex(1.0) }
            .isInstanceOf(IllegalArgumentException::class.java)
    }
}
