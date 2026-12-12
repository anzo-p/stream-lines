package net.anzop.gather.repository.influxdb

import com.fasterxml.jackson.databind.JsonNode
import com.fasterxml.jackson.databind.SerializationFeature
import com.fasterxml.jackson.databind.node.ObjectNode
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.influxdb.client.domain.WritePrecision
import com.influxdb.client.write.Point
import com.influxdb.query.FluxRecord
import com.influxdb.query.FluxTable
import java.time.Instant
import java.time.temporal.ChronoUnit
import net.anzop.gather.model.marketData.Dataset
import net.anzop.gather.model.marketData.MarketData
import net.anzop.gather.protocol.InfluxField

/** Writes and reads dataset rows as InfluxDB points, following the dataset's mapping in datasets.json. */
internal object InfluxCodec {
    // Rows read back from a query are rolled up per security.
    private const val GROUP_TAG = "ticker"

    private val mapper = jacksonObjectMapper()
        .findAndRegisterModules()
        .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)

    fun <T : MarketData> toPoint(dataset: Dataset<T>, row: T): Point {
        val binding = dataset.binding
        val mapping = binding.mapping
        val tree = mapper.valueToTree<ObjectNode>(row)
        val time = Instant.parse(tree.required(mapping.time.property).asText())

        return Point
            .measurement(binding.measurement)
            .time(time.toEpoch(mapping.time.precision), mapping.time.precision)
            .addTags(mapping.tags.associate { it.name to it.encode(tree.required(it.property)) })
            .addFields(mapping.fields.associate<_, String, Any> { it.name to tree.required(it.property).asDouble() })
    }

    /** Rolls up all records of each security into one row, using each field's rollup. */
    fun <T : MarketData> fromTables(dataset: Dataset<T>, tables: List<FluxTable>): List<T> =
        tables
            .flatMap { it.records }
            .filter { it.field != null }
            .mapNotNull { record -> record.getValueByKey(GROUP_TAG)?.toString()?.let { it to record } }
            .groupBy({ it.first }, { it.second })
            .map { (ticker, records) -> rollUp(dataset, ticker, records.sortedBy { it.time }) }

    private fun <T : MarketData> rollUp(dataset: Dataset<T>, ticker: String, records: List<FluxRecord>): T {
        val mapping = dataset.binding.mapping
        val row = mapper.createObjectNode()

        val time = records.mapNotNull { it.time }.minOrNull()
            ?: throw IllegalArgumentException("Invalid ${mapping.time.property} for ticker: $ticker")
        row.put(mapping.time.property, time.toString())

        mapping.tags.forEach { tag ->
            val stored = records.firstNotNullOfOrNull { it.getValueByKey(tag.name) as? String }
                ?: throw IllegalArgumentException("Invalid ${tag.property} for ticker: $ticker")
            row.set<JsonNode>(tag.property, tag.decode(stored))
        }

        // Records are in time order, so each field's values line up row by row.
        val values = records.groupBy({ it.field!! }, { it.value as? Number })
        fun series(field: InfluxField): List<Double> =
            values[field.name]
                ?.map { it?.toDouble() ?: throw IllegalArgumentException("Invalid ${field.property} for ticker: $ticker") }
                ?.takeIf { it.isNotEmpty() }
                ?: throw IllegalArgumentException("Invalid ${field.property} for ticker: $ticker")

        mapping.fields.forEach { field ->
            row.put(field.property, field.rollup.apply(series(field), field.notional?.let(::series)))
        }

        return mapper.treeToValue(row, dataset.rowType)
    }

    private fun Instant.toEpoch(precision: WritePrecision): Long =
        when (precision) {
            WritePrecision.S -> epochSecond
            WritePrecision.MS -> toEpochMilli()
            WritePrecision.US -> ChronoUnit.MICROS.between(Instant.EPOCH, this)
            WritePrecision.NS -> ChronoUnit.NANOS.between(Instant.EPOCH, this)
        }
}
