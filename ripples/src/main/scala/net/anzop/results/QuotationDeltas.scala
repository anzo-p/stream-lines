package net.anzop.results

import net.anzop.processors.{InfluxMeasurement, QuotesDeltaMeasurement}
import net.anzop.serdes.DataSerializer

import java.time.OffsetDateTime
import java.util.UUID

case class QuotationDeltas(
    measureId: UUID,
    ticker: String,
    timestamp: OffsetDateTime,
    recordCountDelta: Long,
    minAskPriceDelta: BigDecimal,
    minBidPriceDelta: BigDecimal,
    maxAskPriceDelta: BigDecimal,
    maxBidPriceDelta: BigDecimal,
    sumAskQuantityDelta: BigDecimal,
    sumBidQuantityDelta: BigDecimal,
    sumAskNotionalDelta: BigDecimal,
    sumBidNotionalDelta: BigDecimal,
    volumeWeightedAgAskPriceDelta: BigDecimal,
    volumeWeightedAvgBidPriceDelta: BigDecimal,
    bidAskSpreadDelta: BigDecimal,
    spreadMidpointDelta: BigDecimal,
    orderImbalanceDelta: BigDecimal,
    tags: Map[String, String]
  ) extends BaseDelta

object QuotationDeltas {
  implicit val influxSerializer: DataSerializer[QuotationDeltas] = new InfluxDBSerializer

  val measurement: InfluxMeasurement = QuotesDeltaMeasurement

  private class InfluxDBSerializer extends DataSerializer[QuotationDeltas] with Serializable {
    override def serialize(data: QuotationDeltas): String = {
      val tags      = serializeTags(data.tags)
      val timestamp = dateTimeToLong(data.timestamp)
      val fields =
        s"""
           |measure_id="${data.measureId.toString}",
           |record_count_delta=${data.recordCountDelta}i,
           |min_ask_price_delta=${setScale(data.minAskPriceDelta)},
           |min_bid_price_delta=${setScale(data.minBidPriceDelta)},
           |max_ask_price_delta=${setScale(data.maxAskPriceDelta)},
           |max_bid_price_delta=${setScale(data.maxBidPriceDelta)},
           |sum_ask_quantity_delta=${setScale(data.sumAskQuantityDelta)},
           |sum_bid_quantity_delta=${setScale(data.sumBidQuantityDelta)},
           |sum_ask_notional_delta=${setScale(data.sumAskNotionalDelta)},
           |sum_bid_notional_delta=${setScale(data.sumBidNotionalDelta)},
           |volume_weighted_avg_ask_price_delta=${setScale(data.volumeWeightedAgAskPriceDelta)},
           |volume_weighted_avg_bid_price_delta=${setScale(data.volumeWeightedAvgBidPriceDelta)},
           |bid_ask_spread_delta=${setScale(data.bidAskSpreadDelta)},
           |spread_midpoint_delta=${setScale(data.spreadMidpointDelta)},
           |order_imbalance_delta=${setScale(data.orderImbalanceDelta)}
           |""".stripMargin.replaceAll("\n", "")

      s"${measurement.value},$tags $fields $timestamp"
    }
  }
}
