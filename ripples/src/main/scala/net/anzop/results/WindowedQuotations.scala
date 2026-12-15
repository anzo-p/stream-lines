package net.anzop.results

import net.anzop.processors.{InfluxMeasurement, WindowedQuotesMeasurement}
import net.anzop.serdes.DataSerializer

import java.time.OffsetDateTime
import java.util.UUID

case class WindowedQuotations(
    measureId: UUID,
    ticker: String,
    windowStartTime: OffsetDateTime,
    timestamp: OffsetDateTime,
    recordCount: Long,
    minAskPrice: BigDecimal,
    minBidPrice: BigDecimal,
    maxAskPrice: BigDecimal,
    maxBidPrice: BigDecimal,
    sumAskQuantity: BigDecimal,
    sumBidQuantity: BigDecimal,
    sumAskNotional: BigDecimal,
    sumBidNotional: BigDecimal,
    volumeWeightedAgAskPrice: BigDecimal,
    volumeWeightedAvgBidPrice: BigDecimal,
    bidAskSpread: BigDecimal,
    spreadMidpoint: BigDecimal,
    orderImbalance: BigDecimal,
    tags: Map[String, String]
  ) extends BaseWindow

object WindowedQuotations {
  implicit val influxSerializer: DataSerializer[WindowedQuotations] = new InfluxDBSerializer

  val measurement: InfluxMeasurement = WindowedQuotesMeasurement

  private class InfluxDBSerializer extends DataSerializer[WindowedQuotations] with Serializable {
    override def serialize(data: WindowedQuotations): String = {
      val tags      = serializeTags(data.tags)
      val timestamp = dateTimeToLong(data.timestamp)
      val fields =
        s"""
           |measure_id="${data.measureId.toString}",
           |window_start_time=${dateTimeToLong(data.windowStartTime)}i,
           |window_end_time=${timestamp}i,
           |record_count=${data.recordCount}i,
           |min_ask_price=${setScale(data.minAskPrice)},
           |min_bid_price=${setScale(data.minBidPrice)},
           |max_ask_price=${setScale(data.maxAskPrice)},
           |max_bid_price=${setScale(data.maxBidPrice)},
           |sum_ask_quantity=${setScale(data.sumAskQuantity)},
           |sum_bid_quantity=${setScale(data.sumBidQuantity)},
           |sum_ask_notional=${setScale(data.sumAskNotional)},
           |sum_bid_notional=${setScale(data.sumBidNotional)},
           |volume_weighted_avg_ask_price=${setScale(data.volumeWeightedAgAskPrice)},
           |volume_weighted_avg_bid_price=${setScale(data.volumeWeightedAvgBidPrice)},
           |bid_ask_spread=${setScale(data.bidAskSpread)},
           |spread_midpoint=${setScale(data.spreadMidpoint)},
           |order_imbalance=${setScale(data.orderImbalance)}
           |""".stripMargin.replaceAll("\n", "")

      s"${measurement.value},$tags $fields $timestamp"
    }
  }
}
