import "math"

start = duration(v: v.rangeY)
movingAvg = int(v: v.mAvgDays)
fn = if      v.aggFn == "first"  then first
     else if v.aggFn == "last"   then last
     else if v.aggFn == "max"    then max
     else if v.aggFn == "mean"   then mean
     else if v.aggFn == "median" then median
     else if v.aggFn == "min"    then min
     else                             mean

logIf = (value) => if bool(v: v.log) then math.log(x: value) else value

backShift = (multiplier = 0.5) => 
  -duration(v: string(v: int(v: float(v: movingAvg) * multiplier)) + "d")

base = from(bucket: "stream-lines-market-data-historical")
  |> range(start: start, stop: now())
  |> filter(fn: (r) => r["_measurement"] == "index-daily-change-regular-hours-equal-weight")
  |> filter(fn: (r) => r["_field"] == "priceChangeHigh")
  |> map(fn: (r) => ({ r with _value: logIf(value: r._value) }))
  |> keep(columns: ["_time", "_value", "result"])

base
  |> aggregateWindow(every: duration(v: v.aggDays), fn: fn, createEmpty: false)
  |> yield(name: "Index value")

base
  |> movingAverage(n: movingAvg)
  |> timeShift(duration: backShift())
  |> yield(name: "Moving Average")

base
  // kaufman moving avg reactes faster, ie. much less lag
  // https://www.tradingview.com/script/oejqyqHP-Adaptive-Moving-Average-AMA/
  |> kaufmansAMA(n: movingAvg)
  |> timeShift(duration: backShift(multiplier: 0.15))
  |> yield(name: "Kaufman MA")

zeroMarker =
    if bool(v: v.log) then
        base
            |> filter(fn: (r) => false)
    else
        base
            |> keep(columns: ["_time"])
            |> map(fn: (r) => ({r with _time: now(), _value: 0.0}))

zeroMarker
  |> yield(name: "0")