import "date"

excluded = [v.not1, v.not2]

rangeNs = uint(v: v.timeRangeStop) - uint(v: v.timeRangeStart)

condAggregate = (tables=<-) =>
  if      rangeNs <= uint(v:  2d) then tables |> aggregateWindow(every: duration(v: string(v:  1 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  3d) then tables |> aggregateWindow(every: duration(v: string(v:  2 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  4d) then tables |> aggregateWindow(every: duration(v: string(v:  5 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  7d) then tables |> aggregateWindow(every: duration(v: string(v:  7 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v: 14d) then tables |> aggregateWindow(every: duration(v: string(v: 12 * 5) + "m"), fn: mean, createEmpty: false)
  else                                 tables

base = from(bucket: "stream-lines-market-data-realtime")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "trade-aggregates-tumbling-window")
  |> filter(fn: (r) => r._field == "volume_weighted_avg_price")
  |> filter(fn: (r) => r.ticker == v.ticker or v.ticker == "")
  |> filter(fn: (r) => (length(arr: excluded) == 0 or not contains(value: r.ticker, set: excluded)))
  |> condAggregate()
  |> group(columns: ["ticker"])
  |> keep(columns: ["_time", "_value", "ticker"])

open = base
  |> first()
  |> rename(columns: {_value: "open"})
  |> keep(columns: ["ticker", "open"])

pct = join(tables: {cur: base, o: open}, on: ["ticker"])
  |> map(fn: (r) => ({
      _time: r._time,
      ticker: r.ticker,
      _field: "pct_change_today",
      _value: (r._value - r.open) / r.open * 100.0
  }))

result =
  if not bool(v: v.tickers) then
    pct
      |> group(columns: ["_time"])
      |> mean(column: "_value")
      |> map(fn: (r) => ({ r with _field: "pct_change_today" }))
      |> group(columns: ["_field"])
  else
    pct

result |> yield(name: "Price change %")
