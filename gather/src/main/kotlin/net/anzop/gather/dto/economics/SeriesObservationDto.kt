package net.anzop.gather.dto.economics

import com.fasterxml.jackson.annotation.JsonIgnoreProperties
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import kotlinx.serialization.Serializable
import net.anzop.gather.dto.serdes.LocalDateSerializer
import net.anzop.gather.helpers.date.toInstant
import net.anzop.gather.model.economics.EconomicObservation
import org.springframework.validation.annotation.Validated

typealias SeriesObservationsResponse = FredResponse<SeriesObservationDto>

@JsonIgnoreProperties(ignoreUnknown = true)
@Serializable
@Validated
data class SeriesObservationDto(

    @Serializable(with = LocalDateSerializer::class)
    override val date: LocalDate,

    override val value: String
) : FredObservation

/**
 * The rows of [seriesId], one for each date that FRED lists. A date without a value repeats the latest earlier value,
 * so that the rows join to every trading day. Dates before the first value are left out.
 */
fun List<FredObservation>.toEconomicObservations(seriesId: String): List<EconomicObservation> {
    var latest: Pair<LocalDate, Double>? = null
    return sortedBy { it.date }.mapNotNull { observation ->
        observation.number()?.let { latest = observation.date to it }
        latest?.let { (observedOn, value) ->
            EconomicObservation(
                marketTimestamp = observation.date.toInstant(),
                seriesId = seriesId,
                value = value,
                carriedForwardDays = ChronoUnit.DAYS.between(observedOn, observation.date).toInt(),
            )
        }
    }
}
