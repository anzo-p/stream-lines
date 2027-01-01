package dto.economics

import java.time.Instant
import java.time.LocalDate
import net.anzop.gather.dto.economics.SeriesObservationDto
import net.anzop.gather.dto.economics.toEconomicObservations
import net.anzop.gather.model.economics.EconomicObservation
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

internal class SeriesObservationDtoTest {

    private fun observation(date: String, value: String) = SeriesObservationDto(LocalDate.parse(date), value)

    private fun row(date: String, value: Double, carriedForwardDays: Int = 0) =
        EconomicObservation(Instant.parse("${date}T00:00:00Z"), "DGS10", value, carriedForwardDays)

    @Test
    fun `repeats the latest value on a date without one, with the days since that value`() {
        val observations = listOf(
            observation("2026-10-09", "4.10"),
            observation("2026-10-12", "."),
            observation("2026-10-13", "4.12"),
        )

        assertThat(observations.toEconomicObservations("DGS10")).containsExactly(
            row("2026-10-09", 4.10),
            row("2026-10-12", 4.10, carriedForwardDays = 3),
            row("2026-10-13", 4.12),
        )
    }

    @Test
    fun `leaves out the dates before the first value`() {
        val observations = listOf(observation("2026-01-01", "."), observation("2026-01-02", "4.18"))

        assertThat(observations.toEconomicObservations("DGS10")).containsExactly(row("2026-01-02", 4.18))
    }

    @Test
    fun `reads a value with spaces around it`() {
        val rows = listOf(observation("2026-12-17", " 16.25 ")).toEconomicObservations("VIXCLS")

        assertThat(rows.map { it.value }).containsExactly(16.25)
    }

    @Test
    fun `treats a value that is missing, not a number or infinite as no value`() {
        for (value in listOf("", ".", "abc", "NaN", "Infinity", "-Infinity")) {
            val observations = listOf(observation("2026-12-16", "16.00"), observation("2026-12-17", value))

            assertThat(observations.toEconomicObservations("VIXCLS"))
                .`as`(value)
                .extracting<Int> { it.carriedForwardDays }
                .containsExactly(0, 1)
        }
    }

    @Test
    fun `keeps a negative value, as of an inverted yield curve`() {
        val rows = listOf(observation("2026-01-02", "-0.35")).toEconomicObservations("T10Y3M")

        assertThat(rows.map { it.value }).containsExactly(-0.35)
    }

    @Test
    fun `reads the dates in order, whatever order they come in`() {
        val observations = listOf(observation("2026-10-13", "4.12"), observation("2026-10-09", "4.10"))

        assertThat(observations.toEconomicObservations("DGS10")).containsExactly(
            row("2026-10-09", 4.10),
            row("2026-10-13", 4.12),
        )
    }
}
