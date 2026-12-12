package protocol

import net.anzop.gather.protocol.Rollup
import org.assertj.core.api.Assertions.assertThat
import org.assertj.core.api.Assertions.assertThatThrownBy
import org.junit.jupiter.api.Test

internal class RollupTest {
    @Test
    fun readsProtocolNames() {
        assertThat(Rollup.parse("volumeWeighted")).isEqualTo(Rollup.VOLUME_WEIGHTED)
        assertThat(Rollup.parse("mean")).isEqualTo(Rollup.MEAN)
        assertThatThrownBy { Rollup.parse("MEAN") }.isInstanceOf(IllegalStateException::class.java)
    }

    @Test
    fun weighsPricesByShareVolume() {
        // 100 shares at 10 and 300 shares at 20: (1_000 + 6_000) / 400.
        assertThat(Rollup.VOLUME_WEIGHTED.apply(listOf(10.0, 20.0), listOf(1_000.0, 6_000.0))).isEqualTo(17.5)
    }

    @Test
    fun leavesOutRowsWithoutVolume() {
        assertThat(Rollup.VOLUME_WEIGHTED.apply(listOf(10.0, 20.0), listOf(1_000.0, 0.0))).isEqualTo(10.0)
        assertThat(Rollup.VOLUME_WEIGHTED.apply(listOf(10.0, 20.0), listOf(0.0, 0.0))).isEqualTo(15.0)
    }

    @Test
    fun needsANotionalForEachPrice() {
        assertThatThrownBy { Rollup.VOLUME_WEIGHTED.apply(listOf(10.0, 20.0), listOf(1_000.0)) }
            .isInstanceOf(IllegalArgumentException::class.java)
        assertThatThrownBy { Rollup.VOLUME_WEIGHTED.apply(listOf(10.0)) }
            .isInstanceOf(IllegalArgumentException::class.java)
    }
}
