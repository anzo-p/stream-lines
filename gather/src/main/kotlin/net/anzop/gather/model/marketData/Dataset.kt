package net.anzop.gather.model.marketData

import java.time.Instant
import kotlin.reflect.full.memberProperties
import net.anzop.gather.model.economics.EconomicObservation
import net.anzop.gather.protocol.DatasetBinding
import net.anzop.gather.protocol.DatasetRegistry

/** A row of a dataset in protocol/datasets/datasets.json. */
interface DatasetRow {
    val marketTimestamp: Instant
}

/** Connects a row type to a dataset in protocol/datasets/datasets.json, which names its Influx measurement. */
class Dataset<T : DatasetRow>(val id: String, val rowType: Class<T>) {
    val binding: DatasetBinding
        get() = DatasetRegistry.binding(id)

    val measurement: String
        get() = binding.measurement

    /** The values that the dataset's schema lists for [property]. */
    fun allowedValues(property: String): List<String> =
        binding.allowedValues[property]
            ?: throw IllegalStateException("${binding.schema} lists no allowed values for $property")

    override fun toString(): String = id
}

object Datasets {
    val SECURITIES_SEMI_HOURLY_PRICES = Dataset("securities-semi-hourly-prices", BarData::class.java)
    val SECURITIES_DAILY_CHANGE_REGULAR_HOURS = Dataset("securities-daily-change-regular-hours", PriceChange::class.java)
    val SECURITIES_DAILY_CHANGE_EXTENDED_HOURS = Dataset("securities-daily-change-extended-hours", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_REGULAR_HOURS_EQUAL_WEIGHT =
        Dataset("index-daily-change-regular-hours-equal-weight", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_REGULAR_HOURS_CAP_WEIGHT =
        Dataset("index-daily-change-regular-hours-cap-weight", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_EXTENDED_HOURS_EQUAL_WEIGHT =
        Dataset("index-daily-change-extended-hours-equal-weight", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_EXTENDED_HOURS_CAP_WEIGHT =
        Dataset("index-daily-change-extended-hours-cap-weight", PriceChange::class.java)
    val ECONOMIC_SERIES_DAILY = Dataset("economic-series-daily", EconomicObservation::class.java)

    val all: List<Dataset<*>> = listOf(
        SECURITIES_SEMI_HOURLY_PRICES,
        SECURITIES_DAILY_CHANGE_REGULAR_HOURS,
        SECURITIES_DAILY_CHANGE_EXTENDED_HOURS,
        INDEX_DAILY_CHANGE_REGULAR_HOURS_EQUAL_WEIGHT,
        INDEX_DAILY_CHANGE_REGULAR_HOURS_CAP_WEIGHT,
        INDEX_DAILY_CHANGE_EXTENDED_HOURS_EQUAL_WEIGHT,
        INDEX_DAILY_CHANGE_EXTENDED_HOURS_CAP_WEIGHT,
        ECONOMIC_SERIES_DAILY,
    )

    /** Fails if a dataset does not comply to ..protocol/datasets/datasets.json */
    fun verifySchemaCompliance() =
        all.forEach { dataset ->
            val schemaProperties = dataset.binding.properties
            val rowProperties = dataset.rowType.kotlin.memberProperties.map { it.name }.toSet()
            check(rowProperties == schemaProperties) {
                "${dataset.rowType.simpleName} properties $rowProperties do not match " +
                    "${dataset.binding.schema} properties $schemaProperties for dataset ${dataset.id}"
            }
        }
}

enum class IndexWeighting(val weightOf: (PriceChange) -> Double) {
    EQUAL_WEIGHT(PriceChange::weightInEqualIndex),
    CAP_WEIGHT(PriceChange::weightInCapIndex),
}

enum class IndexSession(
    val members: Dataset<PriceChange>,
    val regularHours: Boolean,
    private val equalWeightIndex: Dataset<PriceChange>,
    private val capWeightIndex: Dataset<PriceChange>,
) {
    REGULAR_HOURS(
        members = Datasets.SECURITIES_DAILY_CHANGE_REGULAR_HOURS,
        regularHours = true,
        equalWeightIndex = Datasets.INDEX_DAILY_CHANGE_REGULAR_HOURS_EQUAL_WEIGHT,
        capWeightIndex = Datasets.INDEX_DAILY_CHANGE_REGULAR_HOURS_CAP_WEIGHT,
    ),
    EXTENDED_HOURS(
        members = Datasets.SECURITIES_DAILY_CHANGE_EXTENDED_HOURS,
        regularHours = false,
        equalWeightIndex = Datasets.INDEX_DAILY_CHANGE_EXTENDED_HOURS_EQUAL_WEIGHT,
        capWeightIndex = Datasets.INDEX_DAILY_CHANGE_EXTENDED_HOURS_CAP_WEIGHT,
    );

    fun index(weighting: IndexWeighting): Dataset<PriceChange> =
        when (weighting) {
            IndexWeighting.EQUAL_WEIGHT -> equalWeightIndex
            IndexWeighting.CAP_WEIGHT -> capWeightIndex
        }

    // Stable key for the stored member state. Equals the members' Influx measurement.
    val code: String
        get() = members.measurement

    companion object {
        fun fromCode(code: String): IndexSession =
            entries.firstOrNull { it.code == code }
                ?: throw IllegalArgumentException("Invalid code: $code for IndexSession")
    }
}
