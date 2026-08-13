import "date"
import "math"
import "timezone"

option location = timezone.location(name: "America/New_York")

excluded = [v.not1, v.not2]
metricParam = v.ms1
rangeNs = uint(v: v.timeRangeStop) - uint(v: v.timeRangeStart)

sign = (x) => if x > 0.0 then 1 else if x < 0.0 then -1 else 0

condAggregate = (tables=<-) =>
  if      rangeNs <= uint(v:  1d) then tables |> aggregateWindow(every: duration(v: string(v:  1 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  2d) then tables |> aggregateWindow(every: duration(v: string(v:  2 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  3d) then tables |> aggregateWindow(every: duration(v: string(v:  5 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  4d) then tables |> aggregateWindow(every: duration(v: string(v:  8 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  7d) then tables |> aggregateWindow(every: duration(v: string(v: 12 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v: 14d) then tables |> aggregateWindow(every: duration(v: string(v: 24 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v: 21d) then tables |> aggregateWindow(every: duration(v: string(v: 48 * 5) + "m"), fn: mean, createEmpty: false)
  else                                 tables

base = (measurement, fields) =>
  from(bucket: "stream-lines-market-data-realtime")
    |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
    |> filter(fn: (r) => r._measurement == measurement)
    |> filter(fn: (r) => contains(value: r._field, set: fields))
    |> filter(fn: (r) => r.ticker == v.ticker or v.ticker == "")
    |> filter(fn: (r) => length(arr: excluded) == 0 or not contains(value: r.ticker, set: excluded))
    |> group(columns: ["ticker", "_field"])
    |> keep(columns: ["_time", "_field", "_value", "ticker"])

makeTab = (measurement, fields) =>
  base(
    measurement: measurement,
    fields: fields
  )
  |> filter(fn: (r) => r._value != 0.0 or not exists r._value) // if exists, must be nonzero
  |> condAggregate()

wide = union(tables: [
  makeTab(
    measurement: "quotation-aggregates-tumbling-window",
    fields: [
      "volume_weighted_avg_ask_price", "volume_weighted_avg_bid_price"
      "sum_ask_quantity", "sum_bid_quantity", "sum_ask_notional", "sum_bid_notional"
      "bid_ask_spread", "spread_midpoint", "order_imbalance"
    ]
  ),
  makeTab(
    measurement: "trade-aggregates-tumbling-window",
    fields: ["sum_quantity", "sum_notional", "volume_weighted_avg_price"],
  ),
  makeTab(
    measurement: "quotation-deltas",
    fields: [
      "sum_ask_quantity_delta", "sum_bid_quantity_delta", "sum_ask_notional_delta", "sum_bid_notional_delta",
      "volume_weighted_avg_ask_price_delta", "volume_weighted_avg_bid_price_delta",
      "bid_ask_spread_delta", "spread_midpoint_delta", "order_imbalance_delta"
    ]
  ),
  makeTab(
    measurement: "trade-deltas",
    fields: ["sum_quantity_delta", "sum_notional_delta", "volume_weighted_avg_price_delta"]
  )
])
  |> group(columns: ["ticker"])
  |> pivot(rowKey: ["_time", "ticker"], columnKey: ["_field"], valueColumn: "_value")

  // filter out data that would bring nulls into computations, perhaps into recurs
  |> filter(fn: (r) =>
    exists r.volume_weighted_avg_ask_price and exists r.volume_weighted_avg_ask_price_delta and
    //exists r.bid_ask_spread                and exists r.bid_ask_spread_delta                and
    exists r.volume_weighted_avg_price     and exists r.volume_weighted_avg_price_delta
  )

  // filter out bad data - not expected though
  //|> filter(fn: (r) => r.volume_weighted_avg_ask_price > r.volume_weighted_avg_bid_price)

  // filter out boundariss to pre- and post-market that can introduce sudden hops
  //|> filter(fn: (r) => date.hour(t: r._time) * 60 + date.minute(t: r._time) >   9*60 + 30)
  //|> filter(fn: (r) => date.hour(t: r._time) * 60 + date.minute(t: r._time) <= 16*60)

  //|> sort(columns: ["_time"])

metrics = wide
  |> map(fn: (r) => {
    tick                = (r.volume_weighted_avg_ask_price - r.volume_weighted_avg_bid_price) / math.mMax(x: r.spread_midpoint, y: 0.00001)

    prevVwapAsk         = r.volume_weighted_avg_ask_price - r.volume_weighted_avg_ask_price_delta
    prevVwapBid         = r.volume_weighted_avg_bid_price - r.volume_weighted_avg_bid_price_delta
    prevVwapPrice       = r.volume_weighted_avg_price     - r.volume_weighted_avg_price_delta

    askChangeRate       = r.volume_weighted_avg_ask_price_delta / tick
    bidChangeRate       = r.volume_weighted_avg_bid_price_delta / tick
    priceChangeRate     = r.volume_weighted_avg_price_delta / tick

    spreadRate          = r.bid_ask_spread / tick
    safeSpreadRate      = if spreadRate <= 0.0 then float(v: 0.0) else spreadRate
    spreadChangeRate    = r.bid_ask_spread_delta / tick
    midChangeRate       = r.spread_midpoint_delta / tick

    prevImbalance       = r.order_imbalance - r.order_imbalance_delta

    askConcession       = (prevVwapAsk - r.volume_weighted_avg_ask_price) / tick // asks concede by moving down
    bidConcession       = (r.volume_weighted_avg_bid_price - prevVwapBid) / tick // bids concede by moving up
    concession          = bidConcession - askConcession

    tradeInitiator      = if      r.volume_weighted_avg_price > r.spread_midpoint then  1.0 // sellers
                          else if r.volume_weighted_avg_price < r.spread_midpoint then -1.0 // buyers
                          else 0.0

    pricePosition       = (r.volume_weighted_avg_price - r.spread_midpoint) / tick

    return {
      _time: r._time,
      ticker: r.ticker,

      askChangeRate: askChangeRate,
      bidChangeRate: bidChangeRate,
      midChangeRate: midChangeRate,
      askConcession: askConcession,
      bidConcession: bidConcession,
      priceChangeRate: priceChangeRate,
      tradeInitiator: tradeInitiator,

      askNotional: r.sum_ask_notional,
      bidNotional: r.sum_bid_notional,
      tradeNotional: r.sum_notional,
      askQuantity: r.sum_ask_quantity,
      bidQuantity: r.sum_bid_quantity,
      tradeQuantity: r.sum_quantity,

      //         >          0           <            | 
      //   Spread narrows   |     Spread widens      |
      //        Push        |     Retreat, Fear      |
      // Liquidity improves | Liquidity deteriorates |
      spreadChange: spreadChangeRate,

      //          >          0          <           |
      // More buyer pressure | More seller pressure |
      imbalance: r.order_imbalance,

      //                |          +         |       0      |         -         |
      // bid - prev bid |  Buyers bid up     |  Buyers hold |   Buyers retreat  |
      // prev ask - ask | Sellers offer down | Sellers hold |  Sellers retreat  |
      //   leadership   |  Bid-led discovery |              | Ask-led discovery |
      concession: concession,

      agreement:
        if  exists r.concession and exists r.tradeInitiator
        and sign(x: r.concession) == sign(x: r.tradeInitiator)
        then 1
        else 0,

      //           >      0         <         | 
      // T follows from Q | T disagree with Q |
      conversion: concession * pricePosition,

      //            >          |     0    |           <            |
      //   VWAP closer to ask  | balanced |  VWAP closer to bid    |
      // Buyer-initiated trade |          | Seller-initiated trade |
      //   Ask-side pressure   |          |   Bid-side pressure    |
      //    Aggressive buyer   |          |   Aggressive seller    |
      pricePosition: pricePosition,

      // pressure impact on price
      pressureImpactMid: midChangeRate * prevImbalance,
      pressureImpactPrice: pricePosition * prevImbalance * -1.0,
    }
  })

yValue = (tables=<-, name, valueFn, cumulative=false, agg="none") =>
{
  base = tables
    |> map(fn: (r) => ({
      _time: r._time,
      _field: name,
      _value: float(v: valueFn(r: r)),
      ticker: r.ticker,
      tradeNotional: r.tradeNotional
    }))
    |> keep(columns: ["_time", "_field", "_value", "ticker", "tradeNotional"])

  filtered =
    if v.ticker != "" then
      base |> filter(fn: (r) => r.ticker == v.ticker)
    else
      base

  result =
    if not bool(v: v.tickers) and agg != "none" then
      (if agg == "mean" then
         filtered
           |> map(fn: (r) => ({ r with _value: (r._value * r.tradeNotional) / 1000000.0 }))
           |> drop(columns: ["ticker"])
           |> group(columns: ["_time"])
           |> mean(column: "_value")
           |> group(columns: ["_field"])
       else if agg == "sum" then
         filtered
           |> drop(columns: ["ticker"])
           |> group(columns: ["_time"])
           |> sum(column: "_value")
           |> group(columns: ["_field"])
       else
         filtered)
    else
      filtered

  out =
    if bool(v: v.cumul) and bool(v: cumulative) then
      result
        |> sort(columns: ["_time"])
        |> cumulativeSum(columns: ["_value"])
    else
      result

  return out
}

// rates
if      metricParam == "askChange"        then metrics |> yValue(name: "askChangeRate",        valueFn: (r) => r.askChangeRate,        cumulative: true, agg: "mean")
else if metricParam == "askConcede"       then metrics |> yValue(name: "askConcession",        valueFn: (r) => r.askConcession,        cumulative: true, agg: "mean")
else if metricParam == "bidChange"        then metrics |> yValue(name: "bidChangeRate",        valueFn: (r) => r.bidChangeRate,        cumulative: true, agg: "mean")
else if metricParam == "bidConcede"       then metrics |> yValue(name: "bidConcession",        valueFn: (r) => r.bidConcession,        cumulative: true, agg: "mean")
else if metricParam == "spreadChange"     then metrics |> yValue(name: "spreadChange",         valueFn: (r) => r.spreadChange,         cumulative: true, agg: "mean")
else if metricParam == "midChange"        then metrics |> yValue(name: "midChangeRate",        valueFn: (r) => r.midChangeRate,        cumulative: true, agg: "mean")
else if metricParam == "priceChange"      then metrics |> yValue(name: "priceChangeRate",      valueFn: (r) => r.priceChangeRate,      cumulative: true, agg: "mean")

else if metricParam == "imbalance"        then metrics |> yValue(name: "imbalance",            valueFn: (r) => r.imbalance,            cumulative: true, agg: "mean")
else if metricParam == "concession"       then metrics |> yValue(name: "concession",           valueFn: (r) => r.concession,           cumulative: true, agg: "mean")
else if metricParam == "conversion"       then metrics |> yValue(name: "conversion",           valueFn: (r) => r.conversion,           cumulative: true, agg: "mean")
else if metricParam == "pricePosition"    then metrics |> yValue(name: "pricePosition",        valueFn: (r) => r.pricePosition,        cumulative: true, agg: "mean")
else if metricParam == "pressImpactMid"   then metrics |> yValue(name: "pressureImpactMid",    valueFn: (r) => r.pressureImpactMid,    cumulative: true, agg: "mean")
else if metricParam == "pressImpactPrice" then metrics |> yValue(name: "pressureImpactPrice",  valueFn: (r) => r.pressureImpactPrice,  cumulative: true, agg: "mean")

// dollars
else if metricParam == "askNotional"      then metrics |> yValue(name: "askNotional",          valueFn: (r) => r.askNotional,   agg: "sum")
else if metricParam == "askQuantity"      then metrics |> yValue(name: "askQuantity",          valueFn: (r) => r.askQuantity,   agg: "sum")
else if metricParam == "bidNotional"      then metrics |> yValue(name: "bidNotional",          valueFn: (r) => r.bidNotional,   agg: "sum")
else if metricParam == "bidQuantity"      then metrics |> yValue(name: "bidQuantity",          valueFn: (r) => r.bidQuantity,   agg: "sum")
else if metricParam == "tradeNotional"    then metrics |> yValue(name: "tradeNotional",        valueFn: (r) => r.tradeNotional, agg: "sum")
else if metricParam == "tradeQuantity"    then metrics |> yValue(name: "tradeQuantity",        valueFn: (r) => r.tradeQuantity, agg: "sum")

else                                           metrics |> yValue(name: "midChange",            valueFn: (r) => r.midChangeRate,        cumulative: true)
