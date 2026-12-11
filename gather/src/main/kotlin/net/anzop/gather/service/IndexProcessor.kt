package net.anzop.gather.service

import java.time.Instant
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import net.anzop.gather.config.AlpacaProps
import net.anzop.gather.helpers.date.generateWeekdayRange
import net.anzop.gather.helpers.date.getPreviousBankDay
import net.anzop.gather.helpers.date.toInstant
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.model.MutableIndexMembers
import net.anzop.gather.model.marketData.BarData
import net.anzop.gather.model.marketData.IndexSeries
import net.anzop.gather.model.marketData.PriceChange
import net.anzop.gather.model.marketData.mean
import net.anzop.gather.repository.dynamodb.IndexMemberRepository
import net.anzop.gather.repository.dynamodb.IndexStaleRepository
import net.anzop.gather.repository.influxdb.MarketDataRepository
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service

@Service
class IndexProcessor(
    private val alpacaProps: AlpacaProps,
    private val indexMemberCreator: IndexMemberCreator,
    private val indexMemberRepository: IndexMemberRepository,
    private val indexStaleRepository: IndexStaleRepository,
    private val marketDataRepository: MarketDataRepository,
) {
    private val logger = LoggerFactory.getLogger(IndexProcessor::class.java)

    //private var asyncRecordsToInsert = mutableListOf<PriceChange>()

    fun run() =
        try {
            IndexSeries.entries.forEach(::process)
            //marketDataRepository.saveAsync(asyncRecordsToInsert)
        } catch (e: Exception) {
            logger.error("IndexProcessor failed", e)
        } finally {
            indexStaleRepository.deleteIndexStaleFrom()
            //asyncRecordsToInsert.clear()
        }

    private fun process(series: IndexSeries) {
        val startDate = resolveStartDate(series)
        val processingPeriod = generateWeekdayRange(
            startDate = startDate,
            endDate = Instant.now().toLocalDate()
        )
        logger.info("Processing index for ${series.code} from $startDate for ${processingPeriod.size} days")

        val securities = indexMemberRepository
            .getMemberSecurities(series)
            .toMutableMap()

        val initialIndexValue = marketDataRepository
            .getIndexValueAt(series, startDate)
            ?: 1.0
        logger.info("Starting Index Value is: $initialIndexValue")

        val latestIndexValue = processPeriod(
            series = series,
            period = processingPeriod,
            securities = securities,
            initIndexValue = initialIndexValue
        )
        logger.info("Final Index Value is: $latestIndexValue")

        indexMemberRepository.storeMemberSecurities(series, securities)
    }

    // Calculating only stale and/or missing data leads to near 100% optimization on regular runs
    fun resolveStartDate(series: IndexSeries): LocalDate =
        if (indexMemberRepository.getMemberSecurities(series).isEmpty()) {
            logger.info("No existing index members for ${series.code}, starting from earliest historical date")
            alpacaProps.earliestHistoricalDate
        } else {
            minOf(
                indexStaleRepository
                    .getIndexStaleFrom()
                    .also { logger.info("Index stale from date for ${series.code} is $it") }
                    ?: alpacaProps.earliestHistoricalDate,
                marketDataRepository
                    .latestIndexTime(series)
                    .also { logger.info("Latest stored market data for ${series.code} is $it") }
                    ?.toLocalDate()
                    ?: alpacaProps.earliestHistoricalDate
            )
        }

    private fun processPeriod(
        series: IndexSeries,
        period: List<LocalDate>,
        securities: MutableIndexMembers,
        initIndexValue: Double
    ): Double {
        val initialDay = period
            .first()
            .getPreviousBankDay()

        val initialPrices = marketDataRepository
            .dailyBars(
                date = initialDay,
                onlyRegularTradingHours = series.regularHours
            )
            .associate { it.ticker to it.volumeWeightedAvgPrice }

        return foldPeriod(
            series = series,
            period = period,
            securities = securities,
            initDay = initialDay,
            initPrices = initialPrices,
            initIndexValue = initIndexValue
        )
    }

    private fun foldPeriod(
        series: IndexSeries,
        period: List<LocalDate>,
        securities: MutableIndexMembers,
        initDay: LocalDate,
        initPrices: Map<String, Double>,
        initIndexValue: Double
    ): Double =
        period.fold(initIndexValue) { currIndexValue, date ->
            if (ChronoUnit.DAYS.between(alpacaProps.earliestHistoricalDate, date) % 61 == 0L) {
                logger.info("Processing ${series.code}. Current date: $date, current index value: $currIndexValue")
            }

            val bars = marketDataRepository.dailyBars(
                date = date,
                onlyRegularTradingHours = series.regularHours
            )

            bars.forEach { bar ->
                securities.computeIfAbsent(bar.ticker) {
                    indexMemberCreator.createIndexMember(
                        bar = bar,
                        series = series,
                        inclusionDate = date,
                        indexValueAtInclusion = currIndexValue
                    )
                }

                if (date == period.first()) {
                    securities.keys.forEach { ticker ->
                        val existingMember = requireNotNull(securities[ticker]) {
                            "IndexMember entry for ticker $ticker is missing"
                        }

                        securities[ticker] = indexMemberCreator.updatePrevDay(
                            indexMember = existingMember,
                            prevDayDate = initDay,
                            prevDayAvgPrice = initPrices[ticker] ?: bar.volumeWeightedAvgPrice
                        )
                    }
                }
            }

            val priceChanges = processBars(series, securities, bars, date)

            marketDataRepository.saveAsync(series.members, priceChanges)
            //asyncRecordsToInsert.addAll(priceChanges)

            resolveIndexValue(series, priceChanges, currIndexValue)
        }

    private fun processBars(
        series: IndexSeries,
        securities: MutableIndexMembers,
        bars: List<BarData>,
        indexDate: LocalDate
    ): List<PriceChange> =
        bars.mapNotNull { bar ->
            check(bar.regularTradingHours || !series.regularHours) {
                "bar data for ticker: ${bar.ticker} on day: $indexDate contains extended hours trades\n" +
                    bar.toString()
            }

            securities[bar.ticker]?.let { entry ->
                fun normalize(price: Double): Double =
                    (price / entry.introductionPrice) * entry.indexValueWhenIntroduced

                securities[bar.ticker] = indexMemberCreator.updatePrevDay(
                    indexMember = entry,
                    prevDayDate = indexDate,
                    prevDayAvgPrice = bar.volumeWeightedAvgPrice
                )

                PriceChange(
                    company = bar.company,
                    ticker = bar.ticker,
                    regularTradingHours = series.regularHours,
                    marketTimestamp = indexDate.toInstant(),
                    priceChangeOpen = normalize(bar.openingPrice),
                    priceChangeClose = normalize(bar.closingPrice),
                    priceChangeHigh = normalize(bar.highPrice),
                    priceChangeLow = normalize(bar.lowPrice),
                    priceChangeAvg = normalize(bar.volumeWeightedAvgPrice),
                    prevPriceChangeAvg = normalize(entry.prevDayData.avgPrice),
                    totalTradingValue = bar.totalTradingValue
                )
            }
        }

    private fun resolveIndexValue(
        series: IndexSeries,
        priceChanges: List<PriceChange>,
        indexValue: Double
    ): Double =
        priceChanges.takeIf { it.isNotEmpty() }
            ?.let { createIndex(series, it) }
            ?.priceChangeAvg
            ?: indexValue

    private fun createIndex(series: IndexSeries, priceChanges: List<PriceChange>): PriceChange {
        val indexBar = priceChanges
            .mean()
            .copy(
                regularTradingHours = series.regularHours,
                company = "INDEX",
                ticker = "INDEX"
            )

        marketDataRepository.saveAsync(series.index, listOf(indexBar))
        //asyncRecordsToInsert.add(indexBar)

        return indexBar
    }
}
