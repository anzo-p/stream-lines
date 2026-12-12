package protocol

import com.fasterxml.jackson.databind.SerializationFeature
import com.fasterxml.jackson.databind.node.ObjectNode
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.influxdb.query.FluxRecord
import com.influxdb.query.FluxTable
import com.networknt.schema.JsonSchemaFactory
import com.networknt.schema.SchemaValidatorsConfig
import com.networknt.schema.SpecVersion
import java.time.Instant
import java.time.LocalDate
import kotlinx.serialization.json.Json
import net.anzop.gather.dto.bars.BarDataDto
import net.anzop.gather.model.MarketDataParams
import net.anzop.gather.model.SourceDataParams
import net.anzop.gather.model.marketData.BarData
import net.anzop.gather.model.marketData.Dataset
import net.anzop.gather.model.marketData.Datasets
import net.anzop.gather.model.marketData.MarketData
import net.anzop.gather.model.marketData.PriceChange
import net.anzop.gather.repository.influxdb.InfluxCodec
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

/** Checks every dataset in Datasets against protocol/json-schema and against what is already stored in InfluxDB. */
internal class DatasetContractTest {
    private val mapper = jacksonObjectMapper()
        .findAndRegisterModules()
        .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)

    private class Case<T : MarketData>(val dataset: Dataset<T>, val row: T, val storedLine: String) {
        fun written(): String = InfluxCodec.toPoint(dataset, row).toLineProtocol()
        fun readBack(lines: List<String>): List<T> = InfluxCodec.fromTables(dataset, fluxTables(lines))
    }

    private val bar = BarData(
        company = "NVIDIA",
        ticker = "NVDA",
        marketTimestamp = Instant.parse("2026-01-02T14:30:00Z"),
        regularTradingHours = true,
        openingPrice = 135.5,
        closingPrice = 137.0,
        highPrice = 138.0,
        lowPrice = 135.0,
        volumeWeightedAvgPrice = 136.5,
        totalTradingValue = 136_500.0,
    )
    private val change = PriceChange(
        company = "NVIDIA",
        ticker = "NVDA",
        marketTimestamp = Instant.parse("2026-01-02T00:00:00Z"),
        regularTradingHours = true,
        priceChangeOpen = 1.01,
        priceChangeClose = 1.02,
        priceChangeHigh = 1.03,
        priceChangeLow = 1.0,
        priceChangeAvg = 1.015,
        prevPriceChangeAvg = 1.005,
        totalTradingValue = 136_500.0,
    )
    private val extendedChange = change.copy(regularTradingHours = false)
    private val index = change.copy(company = "INDEX", ticker = "INDEX")
    private val extendedIndex = extendedChange.copy(company = "INDEX", ticker = "INDEX")

    // Line protocol written by gather before datasets.json drove the Influx mapping. Existing data has this shape.
    private val changeFields = "prevPriceChangeAvg=1.005,priceChangeAvg=1.015,priceChangeClose=1.02," +
        "priceChangeHigh=1.03,priceChangeLow=1.0,priceChangeOpen=1.01,totalTradingValue=136500.0 1767312000000"
    private val cases = listOf(
        Case(
            Datasets.SECURITIES_SEMI_HOURLY_PRICES, bar,
            "securities-semi-hourly-bars-raw,company=NVIDIA,regularTradingHours=true,ticker=NVDA " +
                "closingPrice=137.0,highPrice=138.0,lowPrice=135.0,openingPrice=135.5," +
                "totalTradingValue=136500.0,volumeWeightedAvgPrice=136.5 1767364200000",
        ),
        Case(
            Datasets.SECURITIES_DAILY_CHANGE_REGULAR_HOURS, change,
            "securities-daily-change-regular-hours,company=NVIDIA,regularTradingHours=true,ticker=NVDA $changeFields",
        ),
        Case(
            Datasets.SECURITIES_DAILY_CHANGE_EXTENDED_HOURS, extendedChange,
            "securities-daily-change-extended-hours,company=NVIDIA,regularTradingHours=false,ticker=NVDA $changeFields",
        ),
        Case(
            Datasets.INDEX_DAILY_CHANGE_REGULAR_HOURS, index,
            "index-daily-change-regular-hours,company=INDEX,regularTradingHours=true,ticker=INDEX $changeFields",
        ),
        Case(
            Datasets.INDEX_DAILY_CHANGE_EXTENDED_HOURS, extendedIndex,
            "index-daily-change-extended-hours,company=INDEX,regularTradingHours=false,ticker=INDEX $changeFields",
        ),
    )

    @Test
    fun everyDatasetHasACase() {
        assertThat(cases.map { it.dataset }).containsExactlyInAnyOrderElementsOf(Datasets.all)
    }

    @Test
    fun rowTypesMatchTheirSchemas() {
        Datasets.verifySchemaCompliance()
    }

    @Test
    fun rowsConformToTheirSchemas() {
        cases.forEach { case ->
            val schemaName = case.dataset.binding.schema
            val schema = resource(schemaName).use {
                JsonSchemaFactory.getInstance(SpecVersion.VersionFlag.V202012)
                    .getSchema(it, SchemaValidatorsConfig.builder().formatAssertionsEnabled(true).build())
            }
            val row = mapper.valueToTree<ObjectNode>(case.row)
            assertThat(schema.validate(row))
                .describedAs("%s row for dataset %s must comply with %s: %s", case.row::class.simpleName, case.dataset, schemaName, row)
                .isEmpty()
        }
    }

    @Test
    fun writesWhatIsAlreadyStoredInInflux() {
        cases.forEach { case ->
            assertThat(case.written())
                .describedAs("Influx line protocol for dataset %s", case.dataset)
                .isEqualTo(case.storedLine)
        }
    }

    @Test
    fun readsBackWhatIsStored() {
        cases.forEach { case ->
            assertThat(case.readBack(listOf(case.storedLine)))
                .describedAs("Row read back from Influx for dataset %s", case.dataset)
                .containsExactly(case.row)
        }
    }

    @Test
    fun rollsUpRowsPerTickerUsingTheMapping() {
        val later = bar.copy(
            marketTimestamp = Instant.parse("2026-01-02T15:00:00Z"),
            openingPrice = 137.0,
            closingPrice = 139.0,
            highPrice = 140.0,
            lowPrice = 134.0,
            volumeWeightedAvgPrice = 138.5,
            totalTradingValue = 100_000.0,
        )
        val other = bar.copy(company = "Apple", ticker = "AAPL")
        val case = Case(Datasets.SECURITIES_SEMI_HOURLY_PRICES, bar, "")
        val lines = listOf(later, bar, other).map { Case(case.dataset, it, "").written() }

        assertThat(case.readBack(lines)).containsExactlyInAnyOrder(
            bar.copy(
                openingPrice = 135.5,
                closingPrice = 139.0,
                highPrice = 140.0,
                lowPrice = 134.0,
                // Total notional over total shares, each window's shares being its notional over its VWAP.
                volumeWeightedAvgPrice = 236_500.0 / (136_500.0 / 136.5 + 100_000.0 / 138.5),
                totalTradingValue = 236_500.0,
            ),
            other,
        )
    }

    @Test
    fun alpacaBarConvertsToExpectedBarData() {
        val params = SourceDataParams(
            marketData = MarketDataParams(
                ticker = "NVDA",
                companyName = "NVIDIA",
                startDate = LocalDate.of(2026, 1, 2),
            )
        )
        val dto = Json.decodeFromString<BarDataDto>(
            """
            {"t":"2026-01-02T09:30:00-05:00","o":135.5,"h":138.0,"l":135.0,"c":137.0,"v":1000,"vw":136.5}
            """.trimIndent()
        )
        assertThat(dto.toModel(params)).isEqualTo(bar)
    }

    private fun resource(name: String) =
        checkNotNull(javaClass.getResourceAsStream("/protocol/json-schema/$name")) {
            "Missing shared schema resource: $name"
        }

    private companion object {
        /** Turns line protocol into the records an unpivoted Flux query returns: one per field. */
        fun fluxTables(lines: List<String>): List<FluxTable> =
            lines.flatMap { line ->
                // Fixture values contain no spaces or commas.
                val (series, fieldSet, timestamp) = line.split(' ')
                val seriesParts = series.split(',')
                val tags = seriesParts.drop(1).associate { it.substringBefore('=') to it.substringAfter('=') }
                fieldSet.split(',').map { field ->
                    FluxTable().also { table ->
                        table.records.add(
                            FluxRecord(0).also { record ->
                                record.values["_measurement"] = seriesParts.first()
                                record.values["_time"] = Instant.ofEpochMilli(timestamp.toLong())
                                record.values["_field"] = field.substringBefore('=')
                                record.values["_value"] = field.substringAfter('=').toDouble()
                                record.values.putAll(tags)
                            }
                        )
                    }
                }
            }
    }
}
