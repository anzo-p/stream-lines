package net.anzop.gather.service

import java.net.URI
import java.time.LocalDate
import net.anzop.gather.config.FredProps
import net.anzop.gather.dto.economics.VixDto
import net.anzop.gather.dto.economics.VixResponse
import net.anzop.gather.helpers.date.toOffsetDateTime
import net.anzop.gather.http.client.WebFluxExtensions.getRequest
import net.anzop.gather.http.client.WebFluxExtensions.messagesWithCauses
import net.anzop.gather.http.client.buildGetFredObservationsUri
import net.anzop.gather.model.economics.Vix
import net.anzop.gather.repository.influxdb.MarketDataRepository
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service
import org.springframework.web.reactive.function.client.WebClient

@Service
class VixFetcher(
    private val fredProps: FredProps,
    private val marketDataRepository: MarketDataRepository,
    private val fredWebClient: WebClient
): ThrottlingFetcher(fredProps.maxCallsPerMinute) {

    private val logger = LoggerFactory.getLogger(VixFetcher::class.java)

    fun run() {
        val startDate = resolveStartDate()
        process(startDate)
    }

    private fun resolveStartDate(): LocalDate =
        marketDataRepository
            .latestVixTime()
            .also { logger.info("Last known entry for Vix is $it") }
            ?.toOffsetDateTime()
            ?.toLocalDate()
            ?: fredProps
                .earliestHistoricalDate
                .also { logger.info("No db entry for Vix, defaulting to: $it") }

    private fun process(start: LocalDate) =
        fetch(start)?.let {
            handleResponse(it)
            logger.info("processed ${it.observations.size} Vix entries")
        }

    private fun fetch(
        start: LocalDate,
    ): VixResponse? {
        val uri = buildGetFredObservationsUri(
            baseUrl = URI.create(fredProps.observationsUrl),
            apiKey = fredProps.authentication.apiKey,
            seriesId = Vix.FRED_TICKER,
            startDate = start
        )

        return runCatching {
            fetch { fredWebClient.getRequest<VixResponse>(uri) }
        }.onFailure { ex ->
            logger.warn("Failed to fetch VIX data from ${uri.host}${uri.path}: ${ex.messagesWithCauses()}")
        }.getOrElse { _ ->
            null
        }
    }

    private fun handleResponse(response: VixResponse) =
        response
            .observations
            .fold<VixDto, Vix?>(null) { prevVix, dto ->
                val vix = dto.toModel()
                val toSave = vix ?: prevVix?.copy(
                    date = dto.date,
                    carryForwardFrom = prevVix.date
                )

            when (toSave) {
                null -> logger.warn("Skipping Vix observation with invalid value: ${dto.value} for date ${dto.date}")
                else -> marketDataRepository.save(toSave)
            }

            vix ?: prevVix
        }
}
