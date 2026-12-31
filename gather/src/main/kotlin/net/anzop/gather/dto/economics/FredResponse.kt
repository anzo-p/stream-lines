package net.anzop.gather.dto.economics

import com.fasterxml.jackson.annotation.JsonIgnoreProperties
import java.time.LocalDate
import kotlinx.serialization.Serializable

interface FredObservation {
    val date: LocalDate
    val value: String
}

/** The observation's value as a number, or null when FRED has none for the date, which it marks with ".". */
fun FredObservation.number(): Double? =
    value.trim()
        .takeUnless { it.isEmpty() || it == "." }
        ?.toDoubleOrNull()
        ?.takeIf { it.isFinite() }

@JsonIgnoreProperties(ignoreUnknown = true)
@Serializable
data class FredResponse<T>(
    val observations: List<T>
)
