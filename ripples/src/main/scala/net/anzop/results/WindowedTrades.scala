package net.anzop.results

import net.anzop.processors.{InfluxMeasurement, WindowedTradesMeasurement}
import net.anzop.serdes.DataSerializer

import java.time.OffsetDateTime
import java.util.UUID

case class WindowedTrades(
    measureId: UUID,
    ticker: String,
    windowStartTime: OffsetDateTime,
    timestamp: OffsetDateTime,
    recordCount: Long,
    priceAtWindowStart: BigDecimal,
    minPrice: BigDecimal,
    maxPrice: BigDecimal,
    priceAtWindowEnd: BigDecimal,
    sumQuantity: BigDecimal,
    sumNotional: BigDecimal,
    volumeWeightedAvgPrice: BigDecimal,
    tags: Map[String, String]
  ) extends BaseWindow

object WindowedTrades {
  implicit val influxSerializer: DataSerializer[WindowedTrades] = new InfluxDBSerializer

  val measurement: InfluxMeasurement = WindowedTradesMeasurement

  private class InfluxDBSerializer extends DataSerializer[WindowedTrades] with Serializable {
    override def serialize(data: WindowedTrades): String = {
      val tags      = serializeTags(data.tags)
      val timestamp = dateTimeToLong(data.timestamp)
      val fields =
        s"""
           |measure_id="${data.measureId.toString}",
           |window_start_time=${dateTimeToLong(data.windowStartTime)}i,
           |window_end_time=${timestamp}i,
           |record_count=${data.recordCount}i,
           |price_at_window_start=${setScale(data.priceAtWindowStart)},
           |min_price=${setScale(data.minPrice)},
           |max_price=${setScale(data.maxPrice)},
           |price_at_window_end=${setScale(data.priceAtWindowEnd)},
           |sum_quantity=${setScale(data.sumQuantity)},
           |sum_notional=${setScale(data.sumNotional)},
           |volume_weighted_avg_price=${setScale(data.volumeWeightedAvgPrice)}
           |""".stripMargin.replaceAll("\n", "")

      s"${measurement.value},$tags $fields $timestamp"
    }
  }
}
