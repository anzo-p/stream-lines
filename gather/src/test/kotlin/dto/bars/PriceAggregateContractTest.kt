package dto.bars

import com.fasterxml.jackson.databind.SerializationFeature
import com.fasterxml.jackson.databind.node.ObjectNode
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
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
import net.anzop.gather.model.marketData.Measurement
import net.anzop.gather.repository.influxdb.repository.toPoint
import org.assertj.core.api.Assertions.assertThat
import org.junit.jupiter.api.Test

internal class PriceAggregateContractTest {
    private val schemaName = "price-aggregate.v1.schema.json"
    private val measurement = Measurement.SECURITIES_SEMI_HOURLY_BARS_RAW
    private val mapper = jacksonObjectMapper()
        .findAndRegisterModules()
        .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
    private val bar = alpacaBar()
    private val datasetName = "securities-semi-hourly-prices"

    @Test
    fun influxMeasurementMatchesDatasetBinding() {
        val registry = schemaResource("datasets.json").use { mapper.readTree(it) }
        val dataset = registry.path("datasets").path(datasetName)
        val declaredMeasurement = dataset.path("influx").path("measurement").asText()

        val line = toPoint(bar).toLineProtocol()
        val writtenMeasurement = line.substringBefore(' ').substringBefore(',')
        assertThat(writtenMeasurement)
            .describedAs("Influx measurement declared for dataset '%s' in datasets.json", datasetName)
            .isEqualTo(declaredMeasurement)

        assertThat(dataset.path("schema").asText())
            .describedAs("Schema declared for dataset '%s' in datasets.json", datasetName)
            .isEqualTo(schemaName)
    }

    @Test
    fun influxPointMatchesSharedMapping() {
        val registry = schemaResource("datasets.json").use { mapper.readTree(it) }
        val mappingName = registry.path("datasets").path(datasetName).path("influx").path("mapping").asText()
        val mapping = registry.path("influxMappings").path(mappingName)
        check(mapping.isObject) { "datasets.json has no influxMappings.$mappingName" }
        val row = mapper.valueToTree<ObjectNode>(bar)

        val point = toPoint(bar)
        val timestamp = mapping.path("timestamp")
        assertThat(timestamp.path("property").asText()).isEqualTo("marketTimestamp")
        assertThat(point.precision.name.lowercase())
            .describedAs("Influx write precision vs influxMappings.%s", mappingName)
            .isEqualTo(timestamp.path("writePrecision").asText())
        assertThat(point.time?.toLong()).isEqualTo(bar.marketTimestamp.toEpochMilli())

        // Fixture values contain no spaces, commas or '=' so the line protocol splits cleanly.
        val (head, fieldPart) = point.toLineProtocol().split(' ')
        val tags = head.split(',').drop(1).associate { it.substringBefore('=') to it.substringAfter('=') }
        val fields = fieldPart.split(',').associate { it.substringBefore('=') to it.substringAfter('=') }

        val expectedTags = mapping.path("tags").fields().asSequence().associate { (property, spec) ->
            val raw = row.path(property).asText()
            spec.path("name").asText() to (spec.path("encoding").path(raw).textValue() ?: raw)
        }
        assertThat(tags)
            .describedAs("Influx tags vs influxMappings.%s", mappingName)
            .isEqualTo(expectedTags)

        val expectedFields = mapping.path("fields").fields().asSequence().associate { (property, spec) ->
            check(spec.path("type").asText() == "float") { "Unsupported Influx field type for $property" }
            spec.path("name").asText() to row.path(property).asDouble()
        }
        assertThat(fields.keys)
            .describedAs("Influx fields vs influxMappings.%s", mappingName)
            .isEqualTo(expectedFields.keys)
        fields.forEach { (name, value) ->
            assertThat(value)
                .describedAs("Influx field %s must be a float, not an integer or string", name)
                .doesNotEndWith("i")
                .doesNotStartWith("\"")
            assertThat(value.toDouble()).describedAs("Influx field %s", name).isEqualTo(expectedFields.getValue(name))
        }
    }

    @Test
    fun normalizedBarConformsToSharedPriceAggregateSchema() {
        val schema = schemaResource(schemaName).use {
            JsonSchemaFactory.getInstance(SpecVersion.VersionFlag.V202012)
                .getSchema(it, SchemaValidatorsConfig.builder().formatAssertionsEnabled(true).build())
        }

        val aggregate = mapper.valueToTree<ObjectNode>(bar)
        aggregate.remove("measurement") // The binding identifies the measurement outside the row.
        assertThat(schema.validate(aggregate))
            .describedAs(
                "BarData for Influx measurement '%s' must comply with %s. Actual row %s",
                measurement.code,
                schemaName,
                aggregate,
            )
            .isEmpty()
    }

    @Test
    fun alpacaBarConvertsToExpectedBarData() {
        val expectedBar = BarData(
            measurement = measurement,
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
        assertThat(bar)
            .describedAs("BarData values converted from the Alpaca fixture for %s", schemaName)
            .isEqualTo(expectedBar)
    }

    private fun alpacaBar(): BarData {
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
        return dto.toModel(measurement, params)
    }

    private fun schemaResource(name: String) =
        checkNotNull(javaClass.getResourceAsStream("/protocol/json-schema/$name")) {
            "Missing shared schema resource: $name"
        }
}
