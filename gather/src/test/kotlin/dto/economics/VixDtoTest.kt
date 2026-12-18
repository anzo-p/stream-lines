package dto.economics

import java.time.LocalDate
import net.anzop.gather.dto.economics.VixDto
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

internal class VixDtoTest {

    private val date = LocalDate.of(2026, 12, 17)

    @Test
    fun `reads a level of zero or more`() {
        assertEquals(16.25, VixDto(date, " 16.25 ").toModel()?.value)
        assertEquals(0.0, VixDto(date, "0").toModel()?.value)
    }

    @Test
    fun `skips a value that is missing, not a number, infinite or negative`() {
        for (value in listOf("", ".", "abc", "NaN", "Infinity", "-Infinity", "-1.5")) {
            assertNull(VixDto(date, value).toModel(), value)
        }
    }
}
