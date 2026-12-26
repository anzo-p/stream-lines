package net.anzop.gather.service

import java.time.Instant
import java.time.LocalDate
import java.time.temporal.ChronoUnit
import net.anzop.gather.config.AlpacaProps
import net.anzop.gather.helpers.date.generateWeekdayRange
import net.anzop.gather.helpers.date.toInstant
import net.anzop.gather.helpers.date.toLocalDate
import net.anzop.gather.model.IndexMember
import net.anzop.gather.model.MutableIndexMembers
import net.anzop.gather.model.PrevDayData
import net.anzop.gather.model.marketData.BarData
import net.anzop.gather.model.marketData.IndexSession
import net.anzop.gather.model.marketData.IndexWeighting
import net.anzop.gather.model.marketData.IndexWeighting.EQUAL_WEIGHT
import net.anzop.gather.model.marketData.PriceChange
import net.anzop.gather.model.marketData.capWeights
import net.anzop.gather.model.marketData.equalWeights
import net.anzop.gather.model.marketData.rebalancedIndex
import net.anzop.gather.repository.dynamodb.IndexMemberRepository
import net.anzop.gather.repository.dynamodb.IndexStaleRepository
import net.anzop.gather.repository.influxdb.MarketDataRepository
import net.anzop.gather.repository.s3.ShareCountRepository
import org.slf4j.LoggerFactory
import org.springframework.stereotype.Service

typealias IndexCloses = Map<IndexWeighting, Double>

@Service
class IndexProcessor(
    private val alpacaProps: AlpacaProps,
    private val indexMemberCreator: IndexMemberCreator,
    private val indexMemberRepository: IndexMemberRepository,
    private val indexStaleRepository: IndexStaleRepository,
    private val marketDataRepository: MarketDataRepository,
    private val shareCountRepository: ShareCountRepository,
) {
    private val logger = LoggerFactory.getLogger(IndexProcessor::class.java)

    fun run() =
        try {
            val sharesOutstanding = sharesOutstandingByTicker()
            IndexSession.entries.forEach { process(it, sharesOutstanding) }
        } catch (e: Exception) {
            logger.error("IndexProcessor failed", e)
        } finally {
            indexStaleRepository.deleteIndexStaleFrom()
        }

    private fun sharesOutstandingByTicker(): Map<String, Double> =
        try {
            shareCountRepository.sharesOutstandingByTicker()
        } catch (e: Exception) {
            logger.error("No share counts, so the cap-weight indexes are skipped", e)
            emptyMap()
        }

    private fun process(session: IndexSession, sharesOutstanding: Map<String, Double>) {
        val weightings = IndexWeighting.entries.filter { it == EQUAL_WEIGHT || sharesOutstanding.isNotEmpty() }
        val startDate = resolveStartDate(session, weightings)
        val processingPeriod = generateWeekdayRange(
            startDate = startDate,
            endDate = Instant.now().toLocalDate()
        )
        logger.info("Processing ${session.code} indexes $weightings from $startDate for ${processingPeriod.size} days")

        val previousIndexRows = weightings.associateWith { marketDataRepository.latestIndexRowBefore(session.index(it), startDate) }
        val securities = indexMemberRepository
            .getMemberSecurities(session)
            .toMutableMap()
        startFromPreviousIndexDay(session, securities, previousIndexRows[EQUAL_WEIGHT]?.marketTimestamp?.toLocalDate())

        val initialCloses = previousIndexRows.mapValues { (_, row) -> row?.priceChangeClose ?: 1.0 }
        logger.info("Starting index closes are: $initialCloses")

        val latestCloses = foldPeriod(
            session = session,
            period = processingPeriod,
            securities = securities,
            sharesOutstanding = sharesOutstanding,
            initialCloses = initialCloses
        )
        logger.info("Final index closes are: $latestCloses")

        val withoutShareCount = securities.keys.filter { it !in sharesOutstanding }
        if (sharesOutstanding.isNotEmpty() && withoutShareCount.isNotEmpty()) {
            logger.warn("No share count, so these weigh 0 in the cap-weight index: $withoutShareCount")
        }
        indexMemberRepository.storeMemberSecurities(session, securities)
    }

    // Calculating only stale and/or missing data leads to near 100% optimization on regular runs
    fun resolveStartDate(session: IndexSession, weightings: List<IndexWeighting>): LocalDate =
        if (indexMemberRepository.getMemberSecurities(session).isEmpty()) {
            logger.info("No existing index members for ${session.code}, starting from earliest historical date")
            alpacaProps.earliestHistoricalDate
        } else {
            val staleFrom = indexStaleRepository
                .getIndexStaleFrom()
                .also { logger.info("Index stale from date is $it") }
            val latestIndexDays = weightings.map { weighting ->
                marketDataRepository
                    .latestIndexTime(session.index(weighting))
                    .also { logger.info("Latest stored ${session.index(weighting)} is $it") }
                    ?.toLocalDate()
            }
            (latestIndexDays + staleFrom).minOf { it ?: alpacaProps.earliestHistoricalDate }
        }

    // A stored price from after the previous index day belongs to a run that this one recomputes.
    private fun startFromPreviousIndexDay(
        session: IndexSession,
        securities: MutableIndexMembers,
        previousIndexDay: LocalDate?
    ) {
        val previousCloses = previousIndexDay
            ?.let { marketDataRepository.dailyBars(date = it, onlyRegularTradingHours = session.regularHours) }
            .orEmpty()
            .associate { it.ticker to it.closingPrice }

        securities.replaceAll { ticker, member ->
            val previousDay = previousIndexDay?.let { day ->
                previousCloses[ticker]
                    ?.let { PrevDayData(date = day, closePrice = it) }
                    ?: member.prevDayData?.takeIf { it.date.isBefore(day) }
            }
            member.copy(prevDayData = previousDay)
        }
    }

    private fun foldPeriod(
        session: IndexSession,
        period: List<LocalDate>,
        securities: MutableIndexMembers,
        sharesOutstanding: Map<String, Double>,
        initialCloses: IndexCloses
    ): IndexCloses =
        period.fold(initialCloses) { indexCloses, date ->
            if (ChronoUnit.DAYS.between(alpacaProps.earliestHistoricalDate, date) % 61 == 0L) {
                logger.info("Processing ${session.code}. Current date: $date, current index closes: $indexCloses")
            }

            val bars = marketDataRepository.dailyBars(
                date = date,
                onlyRegularTradingHours = session.regularHours
            )

            bars.forEach { bar ->
                securities.computeIfAbsent(bar.ticker) {
                    indexMemberCreator.createIndexMember(
                        bar = bar,
                        session = session,
                        inclusionDate = date,
                        indexValueAtInclusion = indexCloses.getValue(EQUAL_WEIGHT)
                    )
                }
            }

            val memberRows = processBars(session, securities, sharesOutstanding, bars, date)
            marketDataRepository.saveAsync(session.members, memberRows)

            if (memberRows.isEmpty()) indexCloses
            else indexCloses.mapValues { (weighting, previousClose) ->
                createIndex(session, weighting, memberRows, previousClose).priceChangeClose
            }
        }

    private fun processBars(
        session: IndexSession,
        securities: MutableIndexMembers,
        sharesOutstanding: Map<String, Double>,
        bars: List<BarData>,
        indexDate: LocalDate
    ): List<PriceChange> {
        bars.forEach { bar ->
            check(bar.regularTradingHours || !session.regularHours) {
                "bar data for ticker: ${bar.ticker} on day: $indexDate contains extended hours trades\n" +
                    bar.toString()
            }
        }

        // A member counts from its second day, once it has a previous close to change from.
        val previousCloses = bars
            .mapNotNull { bar -> securities.getValue(bar.ticker).prevDayData?.let { bar.ticker to it.closePrice } }
            .toMap()
        val equalWeights = equalWeights(previousCloses.keys)
        val capWeights = capWeights(
            previousCloses
                .mapNotNull { (ticker, close) -> sharesOutstanding[ticker]?.let { ticker to close * it } }
                .toMap()
        )
        check(sharesOutstanding.isEmpty() || previousCloses.isEmpty() || capWeights.isNotEmpty()) {
            "No member that counts on $indexDate has a share count"
        }

        return bars.map { bar ->
            val member = securities.getValue(bar.ticker)
            securities[bar.ticker] = indexMemberCreator.updatePrevDay(
                indexMember = member,
                prevDayDate = indexDate,
                prevDayClosePrice = bar.closingPrice
            )
            member.priceChange(
                bar = bar,
                session = session,
                indexDate = indexDate,
                weightInEqualIndex = equalWeights[bar.ticker] ?: 0.0,
                weightInCapIndex = capWeights[bar.ticker] ?: 0.0
            )
        }
    }

    private fun IndexMember.priceChange(
        bar: BarData,
        session: IndexSession,
        indexDate: LocalDate,
        weightInEqualIndex: Double,
        weightInCapIndex: Double
    ): PriceChange {
        fun normalize(price: Double): Double =
            (price / introductionClose) * indexValueWhenIntroduced

        return PriceChange(
            company = bar.company,
            ticker = bar.ticker,
            regularTradingHours = session.regularHours,
            marketTimestamp = indexDate.toInstant(),
            priceChangeOpen = normalize(bar.openingPrice),
            priceChangeClose = normalize(bar.closingPrice),
            priceChangeHigh = normalize(bar.highPrice),
            priceChangeLow = normalize(bar.lowPrice),
            priceChangeAvg = normalize(bar.volumeWeightedAvgPrice),
            prevPriceChangeClose = normalize(prevDayData?.closePrice ?: bar.closingPrice),
            totalTradingValue = bar.totalTradingValue,
            weightInEqualIndex = weightInEqualIndex,
            weightInCapIndex = weightInCapIndex
        )
    }

    private fun createIndex(
        session: IndexSession,
        weighting: IndexWeighting,
        memberRows: List<PriceChange>,
        previousIndexClose: Double
    ): PriceChange {
        val indexBar = memberRows
            .rebalancedIndex(previousIndexClose, weighting.weightOf)
            .copy(
                regularTradingHours = session.regularHours,
                company = "INDEX",
                ticker = "INDEX"
            )

        marketDataRepository.saveAsync(session.index(weighting), listOf(indexBar))

        return indexBar
    }
}
