package net.anzop.gather.service

import java.net.URI
import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime
import net.anzop.gather.config.AlpacaProps
import net.anzop.gather.config.CompaniesConfig
import net.anzop.gather.dto.bars.BarDataDto
import net.anzop.gather.dto.bars.BarsResponse
import net.anzop.gather.helpers.date.asAmericaNyToInstant
import net.anzop.gather.helpers.date.toOffsetDateTime
import net.anzop.gather.http.client.WebFluxExtensions.getRequest
import net.anzop.gather.http.client.buildGetHistoricalBarsUri
import net.anzop.gather.model.Company
import net.anzop.gather.model.Security
import net.anzop.gather.model.correctedBy
import net.anzop.gather.model.marketData.Datasets
import net.anzop.gather.repository.dynamodb.IndexStaleRepository
import net.anzop.gather.repository.influxdb.MarketDataRepository
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service
import org.springframework.web.reactive.function.client.WebClient

@Service
class BarDataFetcher(
    private val alpacaProps: AlpacaProps,
    private val companiesConfig: CompaniesConfig,
    private val indexStaleRepository: IndexStaleRepository,
    private val marketDataRepository: MarketDataRepository,
    private val alpacaWebClient: WebClient
) : ThrottlingFetcher(alpacaProps.maxCallsPerMinute) {

    private val logger = LoggerFactory.getLogger(BarDataFetcher::class.java)

    fun run(): Boolean {
        val start = Instant.now()
        val maxDuration = Duration.ofMinutes(alpacaProps.maxExecDurationMinutes)

        val earliestMarketTimestamp: OffsetDateTime = companiesConfig
            .companies
            .flatMap { company -> company.securities.map { security -> company to security } }
            .minOf { (company, security) ->
                val startDateTime = resolveStartDate(security.ticker)
                val latestTsForTicker = processTicker(company, security, startDateTime)

                latestTsForTicker
                    ?.takeIf { it < OffsetDateTime.now().minusWeeks(1L) }
                    ?.also {
                        logger.warn(
                            "Latest marketTimestamp for ${security.ticker}: $it " +
                                    "is older than a week. Check if ticker was changed."
                        )
                    }

                if (Duration.between(start, Instant.now()) > maxDuration) {
                    logger.warn(
                        "Controlled exit after ${maxDuration.toMinutes()} minutes. " +
                                "Post a request to fetch more or wait for scheduled runs to work though the load."
                    )
                    return false
                } else {
                    startDateTime
                }
            }

        logger.info("The earliest processed marketTimestamp was $earliestMarketTimestamp")
        earliestMarketTimestamp.let {
            indexStaleRepository.suggestIndexStaleFrom(it.toLocalDate())
        }

        return true
    }

    private fun resolveStartDate(ticker: String): OffsetDateTime {
        val startDate = marketDataRepository
            // re-fetching latest bar reveals that the ticker in url param still valid
            .latestBarTime(ticker)
            .also { logger.info("Last known marketTimestamp for $ticker is $it") }
            ?: alpacaProps
                .earliestHistoricalDate
                .asAmericaNyToInstant()
                .also { logger.info("No db entry for $ticker, defaulting to alpaca earliest at $it") }

        return startDate
            .toOffsetDateTime()
            .also { logger.info("startDate was set to $it") }
    }

    private tailrec fun processTicker(
        company: Company,
        security: Security,
        startDateTime: OffsetDateTime,
        pageToken: String = "",
        accLatestEntry: OffsetDateTime? = null
    ): OffsetDateTime? {
        val uri = buildGetHistoricalBarsUri(
            baseUrl = URI.create(alpacaProps.dailyBarsUrl),
            feed = alpacaProps.dataSource,
            symbols = listOf(security.ticker),
            timeframe = alpacaProps.barDataTimeframe,
            start = startDateTime,
            pageToken = pageToken
        )
        val response = fetch { alpacaWebClient.getRequest<BarsResponse>(uri) }
        val lastEntry = handleResponse(company, security, response)

        val newLatestEntry = if (accLatestEntry == null || (lastEntry != null && lastEntry > accLatestEntry)) {
            lastEntry
        } else {
            accLatestEntry
        }

        return if (response?.nextPageToken?.isNotEmpty() == true) {
            processTicker(company, security, startDateTime, response.nextPageToken!!, newLatestEntry)
        } else {
            newLatestEntry
        }
    }

    private fun handleResponse(company: Company, security: Security, response: BarsResponse?): OffsetDateTime? =
        response?.let { body ->
            val bars = body.bars
            val n = bars.values.sumOf { it.size }

            when {
                n == 0 -> {
                    logger.warn("Response from Alpaca is empty. Perhaps ticker: " +
                            "${security.ticker} is invalid or outdated.")
                    null
                }
                else -> {
                    logger.info("Fetched $n bars for ${security.ticker} " +
                            "up to ${bars.values.flatten().last().marketTimestamp}")
                    processEntries(company, security, bars.values.flatten())
                }
            }
        }

    private fun processEntries(company: Company, security: Security, barEntries: List<BarDataDto>): OffsetDateTime {
        val bars = barEntries
            .mapNotNull { entry ->
                runCatching {
                    entry.toModel(company, security).correctedBy(companiesConfig.priceCorrections)
                }.onFailure {
                    logger.warn("Validation failed for ${security.ticker} bar data: ${it.message}")
                }.getOrNull()
            }

        marketDataRepository.save(Datasets.SECURITIES_SEMI_HOURLY_PRICES, bars)

        return bars
            .maxOf { it.marketTimestamp }
            .toOffsetDateTime()
    }
}
