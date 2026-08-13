excluded = []

rangeNs = uint(v: v.timeRangeStop) - uint(v: v.timeRangeStart)

condAggregate = (tables=<-) =>
  if      rangeNs <= uint(v:  2d) then tables |> aggregateWindow(every: duration(v: string(v:  1 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  3d) then tables |> aggregateWindow(every: duration(v: string(v:  2 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  4d) then tables |> aggregateWindow(every: duration(v: string(v:  5 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v:  7d) then tables |> aggregateWindow(every: duration(v: string(v:  7 * 5) + "m"), fn: mean, createEmpty: false)
  else if rangeNs <= uint(v: 14d) then tables |> aggregateWindow(every: duration(v: string(v: 12 * 5) + "m"), fn: mean, createEmpty: false)
  else                                 tables

trades = from(bucket: "stream-lines-market-data-realtime")
  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)
  |> filter(fn: (r) => r._measurement == "trade-aggregates-tumbling-window")
  |> filter(fn: (r) => r._field == "sum_notional")
  |> condAggregate()
  |> filter(fn: (r) => r.ticker == v.ticker or v.ticker == "")
  |> filter(fn: (r) => (length(arr: excluded) == 0 or not contains(value: r.ticker, set: excluded)))
  |> keep(columns: ["_time", "_value", "ticker"])

result =
  if not bool(v: v.tickers) then
    trades
      |> group(columns: ["_time"])
      |> sum(column: "_value")
      |> group(columns: ["ticker"])
  else
    trades

result
  |> yield(name: "Notional")
