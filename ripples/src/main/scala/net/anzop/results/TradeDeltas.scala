package net.anzop.results

import net.anzop.processors.{InfluxMeasurement, TradesDeltaMeasurement}
import net.anzop.serdes.DataSerializer

import java.time.OffsetDateTime
import java.util.UUID

case class TradeDeltas(
    measureId: UUID,
    ticker: String,
    timestamp: OffsetDateTime,
    recordCountDelta: Long,
    minPriceDelta: BigDecimal,
    maxPriceDelta: BigDecimal,
    sumQuantityDelta: BigDecimal,
    sumNotionalDelta: BigDecimal,
    volumeWeightedAvgPriceDelta: BigDecimal,
    tags: Map[String, String]
  ) extends BaseDelta

object TradeDeltas {
  implicit val influxSerializer: DataSerializer[TradeDeltas] = new InfluxDBSerializer

  val measurement: InfluxMeasurement = TradesDeltaMeasurement

  private class InfluxDBSerializer extends DataSerializer[TradeDeltas] with Serializable {
    override def serialize(data: TradeDeltas): String = {
      val tags      = serializeTags(data.tags)
      val timestamp = dateTimeToLong(data.timestamp)
      val fields =
        s"""
           |measure_id="${data.measureId.toString}",
           |record_count_delta=${data.recordCountDelta}i,
           |min_price_delta=${setScale(data.minPriceDelta)},
           |max_price_delta=${setScale(data.maxPriceDelta)},
           |sum_quantity_delta=${setScale(data.sumQuantityDelta)},
           |sum_notional_delta=${setScale(data.sumNotionalDelta)},
           |volume_weighted_avg_price_delta=${setScale(data.volumeWeightedAvgPriceDelta)}
           |""".stripMargin.replaceAll("\n", "")

      s"${measurement.value},$tags $fields $timestamp"
    }
  }
}
