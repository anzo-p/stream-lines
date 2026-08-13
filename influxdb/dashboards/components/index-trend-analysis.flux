import "math"

// weighted minmax, where 2.333 divisor on negative values maintans overall scale
zeroCenterScale = (r) => {
    scaledValue = 
        if      r._value > 0.0 then (if r.max > 0.0 then  r._value / r.max                       else 0.0)
        else if r._value < 0.0 then (if r.min < 0.0 then (r._value / math.abs(x: r.min)) / 2.333 else 0.0)
        else 
            0.0
            
    return {r with _value: scaledValue}
}

getBoundary = (tables=<-, fn, label) => 
  tables
    |> group(columns: ["_field"])
    |> fn()
    |> set(key: "_check", value: label)

base = from(bucket: "stream-lines-market-data-historical")
  |> range(start: duration(v: v.rangeY), stop: now())
  |> filter(fn: (r) => r["_measurement"] == "trends-by-statistical-regression")
  |> filter(fn: (r) => contains(value: r._field, set: ["regression_variance", "growth", "regression_slope"]))
  |> map(fn: (r) => ({ r with
      _field: if      r._field == "regression_slope"    then "slope"
              else if r._field == "regression_variance" then "variance"
              else                                           r._field
  }))
  |> keep(columns: ["_time", "_value", "_field"])

boundaries = union(tables: [
  base |> getBoundary(fn: min, label: "min"),
  base |> getBoundary(fn: max, label: "max")
])
  |> pivot(rowKey:["_field"], columnKey: ["_check"], valueColumn: "_value")
 
normalized = join(tables: {d: base, b: boundaries}, on: ["_field"])
  |> map(fn: (r) => zeroCenterScale(r))
  |> drop(columns: ["min", "max"])

if bool(v: v.minmax)
then normalized
else base
