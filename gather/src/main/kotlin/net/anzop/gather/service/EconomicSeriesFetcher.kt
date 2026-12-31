package net.anzop.gather.service

import java.net.URI
import java.time.LocalDate
import net.anzop.gather.config.FredProps
import net.anzop.gather.dto.economics.SeriesObservationsResponse
import net.anzop.gather.dto.economics.toEconomicObservations
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.http.client.WebFluxExtensions.getRequest
import net.anzop.gather.http.client.WebFluxExtensions.messagesWithCauses
import net.anzop.gather.http.client.buildGetFredObservationsUri
import net.anzop.gather.model.marketData.Datasets
import net.anzop.gather.repository.influxdb.MarketDataRepository
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service
import org.springframework.web.reactive.function.client.WebClient

@Service
class EconomicSeriesFetcher(
    private val fredProps: FredProps,
    private val marketDataRepository: MarketDataRepository,
    private val fredWebClient: WebClient
) : ThrottlingFetcher(fredProps.maxCallsPerMinute) {

    private val logger = LoggerFactory.getLogger(EconomicSeriesFetcher::class.java)

    fun run() =
        Datasets.ECONOMIC_SERIES_DAILY
            .allowedValues(SERIES_PROPERTY)
            .forEach(::update)

    private fun update(seriesId: String) {
        val start = startDate(seriesId)
        val response = fetchObservations(seriesId, start) ?: return
        val rows = response.observations.toEconomicObservations(seriesId)
        marketDataRepository.save(Datasets.ECONOMIC_SERIES_DAILY, rows)
        logger.info("Saved ${rows.size} rows of $seriesId from $start")
    }

    private fun startDate(seriesId: String): LocalDate =
        marketDataRepository
            .latestEconomicObservationTime(seriesId)
            ?.toLocalDate()
            ?.minusDays(REFETCHED_DAYS)
            ?: fredProps.earliestHistoricalDate

    private fun fetchObservations(seriesId: String, start: LocalDate): SeriesObservationsResponse? {
        val uri = buildGetFredObservationsUri(
            baseUrl = URI.create(fredProps.observationsUrl),
            apiKey = fredProps.authentication.apiKey,
            seriesId = seriesId,
            startDate = start
        )

        return runCatching {
            fetch { fredWebClient.getRequest<SeriesObservationsResponse>(uri) }
        }.onFailure { ex ->
            logger.warn("Failed to fetch $seriesId from ${uri.host}${uri.path}: ${ex.messagesWithCauses()}")
        }.getOrNull()
    }

    private companion object {
        const val SERIES_PROPERTY = "seriesId"
        const val REFETCHED_DAYS = 14L
    }
}
