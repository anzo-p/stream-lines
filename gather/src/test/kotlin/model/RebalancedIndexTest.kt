package model

import java.time.Instant
import net.anzop.gather.model.marketData.IndexWeighting
import net.anzop.gather.model.marketData.PriceChange
import net.anzop.gather.model.marketData.capWeights
import net.anzop.gather.model.marketData.equalWeights
import net.anzop.gather.model.marketData.rebalancedIndex
import org.assertj.core.api.Assertions.assertThat
import org.assertj.core.api.Assertions.assertThatThrownBy
import org.assertj.core.api.Assertions.within
import org.junit.jupiter.api.Test

internal class RebalancedIndexTest {
    private fun member(
        ticker: String,
        previous: Double,
        close: Double,
        open: Double = close,
        weightInEqualIndex: Double = 0.5,
        weightInCapIndex: Double = 0.5,
    ) =
        PriceChange(
            company = ticker,
            ticker = ticker,
            marketTimestamp = Instant.parse("2026-11-05T00:00:00Z"),
            regularTradingHours = true,
            priceChangeOpen = open,
            priceChangeClose = close,
            priceChangeHigh = close,
            priceChangeLow = close,
            priceChangeAvg = close,
            prevPriceChangeClose = previous,
            totalTradingValue = 1_000.0,
            weightInEqualIndex = weightInEqualIndex,
            weightInCapIndex = weightInCapIndex,
        )

    @Test
    fun equalWeightCountsEveryMemberTheSameWhateverItsLevel() {
        val winner = member("WIN", previous = 2.0, close = 2.2, open = 2.1)
        val laggard = member("LAG", previous = 1.0, close = 0.9, open = 1.0)

        val index = listOf(winner, laggard).rebalancedIndex(8.0, IndexWeighting.EQUAL_WEIGHT.weightOf)

        assertThat(index.prevPriceChangeClose).isEqualTo(8.0)
        assertThat(index.priceChangeClose).isCloseTo(8.0, within(1e-12))
        assertThat(index.priceChangeOpen).isCloseTo(8.0 * (1.05 + 1.0) / 2, within(1e-12))
        assertThat(index.totalTradingValue).isEqualTo(2_000.0)
        assertThat(listOf(index.weightInEqualIndex, index.weightInCapIndex)).containsOnly(1.0)
    }

    @Test
    fun capWeightCountsEachMemberByItsWeight() {
        val giant = member("BIG", previous = 1.0, close = 1.1, weightInCapIndex = 0.9)
        val small = member("SML", previous = 1.0, close = 0.5, weightInCapIndex = 0.1)

        val index = listOf(giant, small).rebalancedIndex(2.0, IndexWeighting.CAP_WEIGHT.weightOf)

        assertThat(index.priceChangeClose).isCloseTo(2.0 * (0.9 * 1.1 + 0.1 * 0.5), within(1e-12))
    }

    @Test
    fun aMemberOnItsFirstDayDoesNotMoveTheIndex() {
        val counted = member("OLD", previous = 1.0, close = 1.1, weightInEqualIndex = 1.0, weightInCapIndex = 1.0)
        val newcomer = member("NEW", previous = 3.0, close = 3.0, open = 2.0, weightInEqualIndex = 0.0, weightInCapIndex = 0.0)

        val index = listOf(counted, newcomer).rebalancedIndex(1.0, IndexWeighting.CAP_WEIGHT.weightOf)

        assertThat(index.priceChangeClose).isCloseTo(1.1, within(1e-12))
        assertThat(index.priceChangeOpen).isCloseTo(1.1, within(1e-12))
        assertThat(index.totalTradingValue).isEqualTo(2_000.0)
    }

    @Test
    fun onTheIndexsFirstDayEveryMemberCountsTheSame() {
        val first = member("ONE", previous = 1.0, close = 1.0, open = 0.9, weightInEqualIndex = 0.0, weightInCapIndex = 0.0)
        val second = member("TWO", previous = 1.0, close = 1.0, open = 1.1, weightInEqualIndex = 0.0, weightInCapIndex = 0.0)

        val index = listOf(first, second).rebalancedIndex(1.0, IndexWeighting.CAP_WEIGHT.weightOf)

        assertThat(index.priceChangeClose).isEqualTo(1.0)
        assertThat(index.priceChangeOpen).isCloseTo(1.0, within(1e-12))
    }

    @Test
    fun equalWeightsShareOneEvenly() {
        assertThat(equalWeights(listOf("A", "B", "C", "D"))).containsExactlyInAnyOrderEntriesOf(
            mapOf("A" to 0.25, "B" to 0.25, "C" to 0.25, "D" to 0.25)
        )
    }

    @Test
    fun capWeightsShareOneByMarketCap() {
        val weights = capWeights(mapOf("BIG" to 3_000.0, "SML" to 1_000.0))

        assertThat(weights).containsExactlyInAnyOrderEntriesOf(mapOf("BIG" to 0.75, "SML" to 0.25))
    }

    @Test
    fun needsMemberRows() {
        assertThatThrownBy { emptyList<PriceChange>().rebalancedIndex(1.0, IndexWeighting.EQUAL_WEIGHT.weightOf) }
            .isInstanceOf(IllegalArgumentException::class.java)
    }
}
