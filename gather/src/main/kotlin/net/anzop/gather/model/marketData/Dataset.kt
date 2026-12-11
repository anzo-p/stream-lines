package net.anzop.gather.model.marketData

import kotlin.reflect.full.memberProperties
import net.anzop.gather.protocol.DatasetBinding
import net.anzop.gather.protocol.DatasetRegistry

/** Connects a row type to a dataset in protocol/json-schema/datasets.json, which names its Influx measurement. */
class Dataset<T : MarketData>(val id: String, val rowType: Class<T>) {
    val binding: DatasetBinding
        get() = DatasetRegistry.binding(id)

    val measurement: String
        get() = binding.measurement

    override fun toString(): String = id
}

object Datasets {
    val SECURITIES_SEMI_HOURLY_PRICES = Dataset("securities-semi-hourly-prices", BarData::class.java)
    val SECURITIES_DAILY_CHANGE_REGULAR_HOURS = Dataset("securities-daily-change-regular-hours", PriceChange::class.java)
    val SECURITIES_DAILY_CHANGE_EXTENDED_HOURS = Dataset("securities-daily-change-extended-hours", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_REGULAR_HOURS = Dataset("index-daily-change-regular-hours", PriceChange::class.java)
    val INDEX_DAILY_CHANGE_EXTENDED_HOURS = Dataset("index-daily-change-extended-hours", PriceChange::class.java)

    val all: List<Dataset<*>> = listOf(
        SECURITIES_SEMI_HOURLY_PRICES,
        SECURITIES_DAILY_CHANGE_REGULAR_HOURS,
        SECURITIES_DAILY_CHANGE_EXTENDED_HOURS,
        INDEX_DAILY_CHANGE_REGULAR_HOURS,
        INDEX_DAILY_CHANGE_EXTENDED_HOURS,
    )

    /** Fails if a dataset does not comply to ..protocol/json-schema/datasets.json */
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

/** The equally weighted indices: each is computed from its member price changes and stored in its own dataset. */
enum class IndexSeries(
    val index: Dataset<PriceChange>,
    val members: Dataset<PriceChange>,
    val regularHours: Boolean,
) {
    REGULAR_HOURS(Datasets.INDEX_DAILY_CHANGE_REGULAR_HOURS, Datasets.SECURITIES_DAILY_CHANGE_REGULAR_HOURS, true),
    EXTENDED_HOURS(Datasets.INDEX_DAILY_CHANGE_EXTENDED_HOURS, Datasets.SECURITIES_DAILY_CHANGE_EXTENDED_HOURS, false);

    /** Stable key for stored index state. Equals the index's Influx measurement. */
    val code: String
        get() = index.measurement

    companion object {
        fun fromCode(code: String): IndexSeries =
            entries.firstOrNull { it.code == code }
                ?: throw IllegalArgumentException("Invalid code: $code for IndexSeries")
    }
}
