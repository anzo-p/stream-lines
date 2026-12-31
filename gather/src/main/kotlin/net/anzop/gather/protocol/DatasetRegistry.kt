package net.anzop.gather.protocol

import com.fasterxml.jackson.databind.JsonNode
import com.fasterxml.jackson.databind.node.BooleanNode
import com.fasterxml.jackson.databind.node.TextNode
import com.fasterxml.jackson.module.kotlin.jacksonObjectMapper
import com.influxdb.client.domain.WritePrecision

/** How a property is combined when several Influx rows are read back as one. */
enum class Rollup(val protocolName: String) {
    FIRST("first"),
    LAST("last"),
    MAX("max"),
    MIN("min"),
    MEAN("mean"),
    SUM("sum"),

    /** Weighs each price by its share volume, taken as the row's notional divided by the price. */
    VOLUME_WEIGHTED("volumeWeighted");

    /** [notional] holds each row's traded notional in the order of [values]. Only VOLUME_WEIGHTED reads it. */
    fun apply(values: List<Double>, notional: List<Double>? = null): Double =
        when (this) {
            FIRST -> values.first()
            LAST -> values.last()
            MAX -> values.max()
            MIN -> values.min()
            MEAN -> values.average()
            SUM -> values.sum()
            VOLUME_WEIGHTED -> volumeWeighted(values, requireNotNull(notional) { "VOLUME_WEIGHTED needs the notional values" })
        }

    companion object {
        fun parse(name: String): Rollup =
            entries.firstOrNull { it.protocolName == name }
                ?: throw IllegalStateException("Unknown rollup $name, expected one of ${entries.map { it.protocolName }}")
    }
}

/** Total notional over total shares. Rows without a positive price and notional carry no volume and are left out. */
private fun volumeWeighted(prices: List<Double>, notional: List<Double>): Double {
    require(prices.size == notional.size) { "Each price needs its notional: ${prices.size} prices, ${notional.size} notionals" }
    val traded = prices.zip(notional).filter { (price, value) -> price > 0 && value > 0 }
    return if (traded.isEmpty()) prices.average()
    else traded.sumOf { (_, value) -> value } / traded.sumOf { (price, value) -> value / price }
}

data class InfluxTime(val property: String, val precision: WritePrecision)

data class InfluxTag(
    val property: String,
    val name: String,
    val propertyType: String,
    val encoding: Map<String, String>,
) {
    fun encode(value: JsonNode): String {
        val raw = value.asText()
        return if (encoding.isEmpty()) raw
        else encoding[raw] ?: throw IllegalArgumentException("No Influx encoding for $property value $raw")
    }

    fun decode(stored: String): JsonNode {
        val raw = if (encoding.isEmpty()) stored
        else encoding.entries.firstOrNull { it.value == stored }?.key
            ?: throw IllegalArgumentException("Unknown Influx value $stored for tag $name")
        return when (propertyType) {
            "boolean" -> BooleanNode.valueOf(
                raw.toBooleanStrictOrNull() ?: throw IllegalArgumentException("Invalid $property $raw")
            )
            else -> TextNode.valueOf(raw)
        }
    }
}

/** [notional] is the field a VOLUME_WEIGHTED rollup weighs by, and null for the other rollups. */
data class InfluxField(val property: String, val name: String, val rollup: Rollup, val notional: InfluxField? = null)

data class InfluxMapping(val time: InfluxTime, val tags: List<InfluxTag>, val fields: List<InfluxField>)

/** A dataset from datasets.json: its row schema and how its rows are stored in InfluxDB. */
data class DatasetBinding(
    val id: String,
    val schema: String,
    val properties: Set<String>,
    val measurement: String,
    val mapping: InfluxMapping,
    val allowedValues: Map<String, List<String>>,
)

/** Reads the shared dataset registry from the classpath (protocol/datasets, copied in at build time). */
object DatasetRegistry {
    private const val DIRECTORY = "/protocol/datasets"
    private val mapper = jacksonObjectMapper()

    private val bindings: Map<String, DatasetBinding> by lazy { load() }

    fun binding(id: String): DatasetBinding =
        bindings[id] ?: throw IllegalStateException("datasets.json has no dataset $id with an Influx binding")

    fun fileKey(id: String): String =
        read("datasets.json").path("datasets").path(id).path("file").path("storage").path("key").textValue()
            ?: throw IllegalStateException("datasets.json has no dataset $id kept as a file")

    private fun read(name: String): JsonNode =
        DatasetRegistry::class.java.getResourceAsStream("$DIRECTORY/$name")
            ?.use { mapper.readTree(it) }
            ?: throw IllegalStateException("Missing protocol resource $DIRECTORY/$name")

    private fun load(): Map<String, DatasetBinding> {
        val registry = read("datasets.json")
        return registry.path("datasets").fields().asSequence()
            .filter { (_, dataset) -> dataset.has("influx") }
            .associate { (id, dataset) -> id to bind(id, dataset, registry.path("influxMappings")) }
    }

    private fun bind(id: String, dataset: JsonNode, mappings: JsonNode): DatasetBinding {
        val schemaName = dataset.path("schema").textValue()
            ?: throw IllegalStateException("Dataset $id has no schema")
        val schemaProperties = read(schemaName).path("properties")
        val propertyTypes = schemaProperties.fields().asSequence()
            .associate { (name, spec) -> name to spec.path("type").asText() }

        val influx = dataset.path("influx")
        val measurement = influx.path("measurement").textValue()?.takeIf { it.isNotBlank() }
            ?: throw IllegalStateException("Dataset $id has no Influx measurement")
        val mappingName = influx.path("mapping").asText()
        val mapping = mappings.path(mappingName)
        check(mapping.isObject) { "Dataset $id refers to missing influxMappings.$mappingName" }

        fun property(name: String, expectedTypes: Set<String>): String {
            val type = propertyTypes[name]
                ?: throw IllegalStateException("influxMappings.$mappingName maps $name, which $schemaName does not define")
            check(type in expectedTypes) {
                "influxMappings.$mappingName maps $name of type $type, expected one of $expectedTypes"
            }
            return name
        }

        val timestamp = mapping.path("timestamp")
        val time = InfluxTime(
            property = property(timestamp.path("property").asText(), setOf("string")),
            precision = WritePrecision.valueOf(timestamp.path("writePrecision").asText().uppercase()),
        )
        val tags = mapping.path("tags").fields().asSequence().map { (name, spec) ->
            InfluxTag(
                property = property(name, setOf("string", "boolean")),
                name = spec.path("name").asText(name),
                propertyType = propertyTypes.getValue(name),
                encoding = spec.path("encoding").fields().asSequence().associate { (raw, stored) -> raw to stored.asText() },
            )
        }.toList()
        val fieldSpecs = mapping.path("fields").fields().asSequence().toList()
        val plainFields = fieldSpecs.map { (name, spec) ->
            check(spec.path("type").asText() == "float") { "influxMappings.$mappingName.$name must be a float field" }
            InfluxField(
                property = property(name, setOf("number")),
                name = spec.path("name").asText(name),
                rollup = Rollup.parse(spec.path("rollup").asText()),
            )
        }
        val fieldsByProperty = plainFields.associateBy { it.property }
        val fields = fieldSpecs.zip(plainFields) { (name, spec), field ->
            val notional = spec.path("notional").textValue()
            if (field.rollup == Rollup.VOLUME_WEIGHTED) {
                val weight = fieldsByProperty[notional]
                check(weight != null && weight != field) {
                    "influxMappings.$mappingName.$name rolls up volumeWeighted, so its notional must name another field"
                }
                field.copy(notional = weight)
            } else {
                check(notional == null) { "influxMappings.$mappingName.$name sets notional, which only volumeWeighted uses" }
                field
            }
        }

        val mapped = listOf(time.property) + tags.map { it.property } + fields.map { it.property }
        check(mapped.size == mapped.toSet().size && mapped.toSet() == propertyTypes.keys) {
            "influxMappings.$mappingName must map each $schemaName property exactly once. " +
                "Mapped: $mapped, schema: ${propertyTypes.keys}"
        }

        val allowedValues = schemaProperties.fields().asSequence()
            .filter { (_, spec) -> spec.has("enum") }
            .associate { (name, spec) -> name to spec.path("enum").map { it.asText() } }

        return DatasetBinding(
            id = id,
            schema = schemaName,
            properties = propertyTypes.keys,
            measurement = measurement,
            mapping = InfluxMapping(time, tags, fields),
            allowedValues = allowedValues,
        )
    }
}
