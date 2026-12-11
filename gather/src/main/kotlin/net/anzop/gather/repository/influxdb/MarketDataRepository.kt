package net.anzop.gather.repository.influxdb

import com.influxdb.client.InfluxDBClient
import com.influxdb.client.WriteApi
import com.influxdb.client.domain.WritePrecision
import com.influxdb.client.write.Point
import com.influxdb.query.FluxTable
import com.influxdb.query.dsl.Flux
import com.influxdb.query.dsl.functions.FilterFlux
import com.influxdb.query.dsl.functions.restriction.Restrictions
import java.time.Instant
import java.time.LocalDate
import net.anzop.gather.config.InfluxDBConfig
import net.anzop.gather.helpers.date.nyseTradingHoursOr24h
import net.anzop.gather.helpers.date.plusOneDayAlmost
import net.anzop.gather.helpers.date.toInstant
import net.anzop.gather.model.economics.Vix
import net.anzop.gather.model.marketData.BarData
import net.anzop.gather.model.marketData.Dataset
import net.anzop.gather.model.marketData.Datasets
import net.anzop.gather.model.marketData.IndexSeries
import net.anzop.gather.model.marketData.MarketData
import org.springframework.stereotype.Repository

/** The only entry point to InfluxDB. Flux queries, points and raw measurement names stay private. */
@Repository
class MarketDataRepository(
    private val influxDBConfig: InfluxDBConfig,
    private val influxDBClient: InfluxDBClient,
    private val influxDBAsyncWriter: WriteApi
) {
    init {
        Datasets.verifySchemaCompliance()
    }

    fun <T : MarketData> save(dataset: Dataset<T>, rows: List<T>) =
        saveBlocking(rows.map { InfluxCodec.toPoint(dataset, it) })

    fun <T : MarketData> saveAsync(dataset: Dataset<T>, rows: List<T>) =
        write(rows.map { InfluxCodec.toPoint(dataset, it) })

    fun save(vix: Vix) =
        saveBlocking(listOf(vix.toPoint()))

    fun firstBarTime(ticker: String): Instant? =
        firstTime(
            measurement = Datasets.SECURITIES_SEMI_HOURLY_PRICES.measurement,
            ticker = ticker
        )

    fun latestBarTime(ticker: String): Instant? =
        latestTime(
            measurement = Datasets.SECURITIES_SEMI_HOURLY_PRICES.measurement,
            ticker = ticker,
        )

    fun latestIndexTime(series: IndexSeries): Instant? =
        latestTime(
            measurement = series.index.measurement,
            ticker = INDEX_TICKER
        )

    fun latestVixTime(): Instant? =
        latestTime(
            measurement = Vix.MEASUREMENT,
            ticker = Vix.TICKER
        )

    fun dailyBars(
        date: LocalDate,
        onlyRegularTradingHours: Boolean,
        ticker: String? = null
    ): List<BarData> {
        val (from, til) = nyseTradingHoursOr24h(date, onlyRegularTradingHours) ?: return emptyList()

        return rollUp(
            dataset = Datasets.SECURITIES_SEMI_HOURLY_PRICES,
            from = from,
            til = til,
            ticker = ticker,
        )
    }

    fun getIndexValueAt(series: IndexSeries, date: LocalDate): Double? =
        firstRow(
            dataset = series.index,
            ticker = INDEX_TICKER,
            since = date.toInstant(),
        )?.priceChangeAvg

    fun <T : MarketData> rollUp(
        dataset: Dataset<T>,
        from: Instant,
        til: Instant? = null,
        ticker: String? = null,
    ): List<T> {
        val tilInstant = til ?: from.plusOneDayAlmost()

        val baseQ = Flux
            .from(influxDBConfig.bucket)
            .range(from, tilInstant)
            .filter(Restrictions.measurement().equal(dataset.measurement))

        val q = ticker?.let {
            baseQ.filter(Restrictions.tag("ticker").equal(it))
        } ?: baseQ

        return InfluxCodec.fromTables(dataset, runQuery(q.toString()))
    }

    private fun <T : MarketData> firstRow(
        dataset: Dataset<T>,
        ticker: String,
        since: Instant? = null,
    ): T? =
        firstTime(
            measurement = dataset.measurement,
            ticker = ticker,
            since ?: Instant.ofEpochMilli(0L)
        )
            ?.let { ts ->
                val q = baseFlux(
                    measurement = dataset.measurement,
                    ticker = ticker,
                    start = ts
                ).filter(Restrictions.time().equal(ts))

                InfluxCodec.fromTables(dataset, runQuery(q.toString())).first()
            }

    private fun firstTime(
        measurement: String,
        ticker: String,
        since: Instant? = null
    ): Instant? {
        val q = baseFlux(
            measurement = measurement,
            ticker = ticker,
            start = since
        )
            .group()
            .min("_time")

        return queryForTimestamp(q)
    }

    private fun latestTime(
        measurement: String,
        ticker: String,
        earlierThan: Instant? = null,
    ): Instant? {
        val q = baseFlux(
            measurement = measurement,
            ticker = ticker,
            stop = earlierThan
        )
            .group()
            .max("_time")

        return queryForTimestamp(q)
    }

    private fun saveBlocking(points: List<Point>) =
        influxDBClient.takeIf { points.isNotEmpty() }
            ?.writeApiBlocking
            ?.writePoints(points)

    private fun baseFlux(
        measurement: String,
        ticker: String,
        start: Instant? = null,
        stop: Instant? = null,
    ): FilterFlux =
        Flux
            .from(influxDBConfig.bucket)
            .range(
                start ?: Instant.ofEpochMilli(0L),
                stop ?: Instant.now()
            )
            .filter(
                Restrictions.and(
                    Restrictions.measurement().equal(measurement),
                    Restrictions.tag("ticker").equal(ticker)
                )
            )

    private fun queryForTimestamp(q: Flux): Instant? =
        runQuery(q.toString())
            .firstOrNull()
            ?.records
            ?.firstOrNull()
            ?.time

    private fun runQuery(q: String): List<FluxTable> =
        influxDBClient
            .queryApi
            .query(q)

    private fun write(points: List<Point>) {
        influxDBAsyncWriter.writePoints(points)
        influxDBAsyncWriter.flush()
    }

    // VIX is not yet described in protocol/json-schema, so its point is written by hand.
    private fun Vix.toPoint(): Point =
        Point
            .measurement(Vix.MEASUREMENT)
            .time(date.toInstant().toEpochMilli(), WritePrecision.MS)
            .addTags(mapOf("ticker" to ticker))
            .addFields(mapOf("value" to value))

    private companion object {
        const val INDEX_TICKER = "INDEX"
    }
}
