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

backShift = (
  multiplier = 0.2 // half of moving avg period + compensation for window aggregate
) => 
  -duration(v: string(v: int(v: float(v: movingAvg) * multiplier)) + "d")

getField = (
  start = start,
  stop = now(),
  measurement = "index-daily-change-regular-hours-equal-weight"
  field,
) => 
  from(bucket: "stream-lines-market-data-historical")
    |> range(start: start, stop: stop)
    |> filter(fn: (r) => r._measurement == measurement)
    |> filter(fn: (r) => r._field == field)

totalTradingValue = getField(field: "totalTradingValue")
  |> map(fn: (r) => ({ r with _value: logIf(value: r._value) }))

//priceChangeAvg = getField(field: "priceChangeAvg")

// this might not be a meaningful result, as it only rates notional to price change in our index
//join(
//    tables: {
//      volume: totalTradingValue,
//      price: priceChangeAvg
//    },
//    on: ["_time"]
//)
//  |> map(fn: (r) => ({ r with _value: r._value_volume / r._value_price }))
//  |> aggregateWindow(every: duration(v: v.aggDays), fn: fn, createEmpty: false)
//  |> keep(columns: ["_time", "_value"])
//  |> yield(name: "Unit volume")

totalTradingValue
  |> aggregateWindow(every: duration(v: v.aggDays), fn: fn, createEmpty: false)
  |> keep(columns: ["_time", "_value"])
  |> yield(name: "Dollar value")

totalTradingValue
  |> aggregateWindow(
        every: duration(v: string(v: int(v: movingAvg)) + "d"),
        fn: mean,
        createEmpty: false
     )
  |> filter(fn: (r) => r._time < now()) // last data point has begun to look like hockey stick tail 19.5.2026
  |> timeShift(duration: backShift())
  |> keep(columns: ["_time", "_value"])
  |> yield(name: "Moving Avg")

zeroMarker =
    if not bool(v: v.log) then
        totalTradingValue
            |> keep(columns: ["_time"])
            |> map(fn: (r) => ({r with _time: now(), _value: 0.0}))
    else
        totalTradingValue
            |> filter(fn: (r) => false)

zeroMarker
  |> yield(name: "0")
