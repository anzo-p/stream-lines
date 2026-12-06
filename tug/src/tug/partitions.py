import re
from dataclasses import dataclass
from datetime import date, time, timedelta
from typing import Optional

from sqlglot import exp
from sqlglot.optimizer.scope import find_all_in_scope


PARTITION_KEY = "partition_start"
TIMESTAMP = "market_timestamp"
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
CLOCK = re.compile(r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?")
COMPARISONS = (exp.EQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
DATE_PREDICATES = (*COMPARISONS, exp.Between, exp.In)
FILTER_HINT = (
    "For every bars scan in this dated query, put literal DATE or UTC TIMESTAMP bounds "
    "on market_timestamp inside the SELECT that reads the bars, or put literal "
    "YYYY-MM-DD partition_start bounds in its WHERE clause."
)


def _day(value):
    if not DAY.fullmatch(value):
        raise ValueError("Expected YYYY-MM-DD")
    return date.fromisoformat(value)


@dataclass(frozen=True)
class BarPartitions:
    first: Optional[date] = None
    latest: Optional[date] = None
    days: Optional[int] = None

    @classmethod
    def from_table(cls, table):
        key = next((key for key in table.get("PartitionKeys", ()) if key["Name"] == PARTITION_KEY), None)
        if key is None:
            return None

        settings = table.get("Parameters", {})
        prefix = f"projection.{PARTITION_KEY}."
        if (
            key.get("Type") != "string"
            or settings.get("projection.enabled") != "true"
            or settings.get(prefix + "type") != "date"
            or settings.get(prefix + "format") != "yyyy-MM-dd"
        ):
            return cls()
        try:
            first, last = [_day(bound.strip()) for bound in settings[prefix + "range"].split(",")]
            interval = int(settings[prefix + "interval"])
            unit = settings[prefix + "interval.unit"]
        except (KeyError, ValueError):
            return cls()

        if first <= last:
            if unit == "MONTHS" and interval == 1 and first.day == last.day == 1:
                return cls(first, last)
            if unit == "DAYS" and interval > 0 and (last - first).days % interval == 0:
                return cls(first, last, interval)
        return cls()

    def start_of(self, day):
        if day < self.first:
            return day
        if self.days is None:
            return day.replace(day=1)
        return day - timedelta(days=(day - self.first).days % self.days)


def _column(expression, name):
    expression = expression.unnest()
    if name == TIMESTAMP:
        if (isinstance(expression, exp.Date) and not expression.args.get("zone")) or (
            isinstance(expression, exp.Cast) and expression.to.this == exp.DataType.Type.DATE
        ):
            expression = expression.this.unnest()
    if isinstance(expression, exp.Column) and expression.name.lower() == name:
        return expression
    return None


def _literal_day(expression, name):
    expression = expression.unnest()
    if name == PARTITION_KEY:
        return (_day(expression.this), True) if expression.is_string else None
    if not isinstance(expression, exp.Cast) or not expression.this.is_string or expression.to.expressions:
        return None
    kind = expression.to.this
    value = expression.this.this
    if kind == exp.DataType.Type.DATE:
        return _day(value), True
    if kind == exp.DataType.Type.TIMESTAMP:
        parts = re.split("[ T]", value, maxsplit=1)
        if len(parts) == 1:
            return _day(parts[0]), True
        day, clock = parts
        if CLOCK.fullmatch(clock):
            midnight = time.fromisoformat(clock[:8]) == time.min and not clock[9:].strip("0")
            return _day(day), midnight
    return None


def _bounds(predicate, name, alias, single_source):
    def column(expression):
        ref = _column(expression, name)
        return ref is not None and (ref.table.lower() == alias or (not ref.table and single_source))

    predicate = predicate.unnest()
    if isinstance(predicate, (exp.And, exp.Or)):
        left = _bounds(predicate.this, name, alias, single_source)
        right = _bounds(predicate.expression, name, alias, single_source)
        if isinstance(predicate, exp.And):
            if left is None or right is None:
                return left or right
            lower = max((value for value in (left[0], right[0]) if value is not None), default=None)
            upper = min((value for value in (left[1], right[1]) if value is not None), default=None)
            return lower, upper
        if left is None or right is None:
            return None
        return (
            min(left[0], right[0]) if left[0] is not None and right[0] is not None else None,
            max(left[1], right[1]) if left[1] is not None and right[1] is not None else None,
        )

    try:
        if isinstance(predicate, exp.Between) and not predicate.args.get("symmetric") and column(predicate.this):
            low = _literal_day(predicate.args["low"], name)
            high = _literal_day(predicate.args["high"], name)
            return (low[0], high[0]) if low is not None and high is not None else None
        if isinstance(predicate, exp.In) and column(predicate.this) and predicate.expressions:
            literals = [_literal_day(value, name) for value in predicate.expressions]
            if all(value is not None for value in literals):
                dates = [value[0] for value in literals]
                return min(dates), max(dates)
        if isinstance(predicate, COMPARISONS):
            kind = type(predicate)
            if column(predicate.this):
                literal = _literal_day(predicate.expression, name)
            elif column(predicate.expression):
                literal = _literal_day(predicate.this, name)
                kind = {exp.LT: exp.GT, exp.LTE: exp.GTE, exp.GT: exp.LT, exp.GTE: exp.LTE}.get(kind, kind)
            else:
                return None
            if literal is not None:
                value, midnight = literal
                if kind in (exp.GTE, exp.GT):
                    if name == PARTITION_KEY and kind is exp.GT and value < date.max:
                        value += timedelta(days=1)
                    return value, None
                if kind in (exp.LTE, exp.LT):
                    if kind is exp.LT and midnight and value > date.min:
                        value -= timedelta(days=1)
                    return None, value
                return value, value
    except ValueError:
        return None
    return None


def _is_dated(predicate, timestamp_names):
    predicate = predicate.unnest()
    if isinstance(predicate, exp.And):
        return _is_dated(predicate.this, timestamp_names) or _is_dated(predicate.expression, timestamp_names)
    if isinstance(predicate, exp.Or):
        return _is_dated(predicate.this, timestamp_names) and _is_dated(predicate.expression, timestamp_names)
    if isinstance(predicate, exp.Not):
        return isinstance(predicate.this.unnest(), COMPARISONS) and _is_dated(predicate.this, timestamp_names)
    if not isinstance(predicate, DATE_PREDICATES):
        return False
    if isinstance(predicate, COMPARISONS) and all(
        isinstance(operand.unnest(), exp.Column) for operand in (predicate.this, predicate.expression)
    ):
        return False
    return any(
        column.name.lower() in timestamp_names for column in find_all_in_scope(predicate, exp.Column)
    )


def enforce_partition_filters(scopes, partitions):
    # Recognize simple aliases of the timestamp in outer WHERE clauses as well.
    timestamp_names = {TIMESTAMP}
    for scope, _ in scopes:
        for value in scope.expression.args.get("expressions", ()):
            if isinstance(value, exp.Alias) and any(_column(value.this, name) for name in timestamp_names):
                timestamp_names.add(value.alias.lower())

    dated_query = False
    unpruned_scan = False
    for scope, scans in scopes:
        query = scope.expression
        where = query.args.get("where")
        filters = [where.this] if where is not None else []
        filters.extend(join.args["on"] for join in query.args.get("joins", ()) if join.args.get("on"))
        filters.extend(
            node.expression.this if isinstance(node.expression, exp.Where) else node.expression
            for node in find_all_in_scope(query, exp.Filter)
        )
        dated_query = dated_query or any(_is_dated(predicate, timestamp_names) for predicate in filters)
        single_source = len(scope.selected_sources) == 1
        for alias, source in scans.items():
            explicit = _bounds(where.this, PARTITION_KEY, alias, single_source) if where is not None else None
            bounds = _bounds(where.this, TIMESTAMP, alias, single_source) if where is not None else None
            if partitions.first is not None and bounds is not None and any(bounds):
                lower, upper = [partitions.start_of(day) if day is not None else None for day in bounds]
                if explicit is not None:
                    first = max(lower or partitions.first, partitions.first)
                    last = min(upper or partitions.latest, partitions.latest)
                    if first <= last and (
                        (explicit[0] is not None and explicit[0] > first)
                        or (explicit[1] is not None and explicit[1] < last)
                    ):
                        raise ValueError(
                            "The partition_start filter excludes a partition in the timestamp range. "
                            "Use the literal market_timestamp bounds and let Tug add the partition filter."
                        )
                    if explicit == (lower, upper):
                        continue
                table = source.args["alias"].this if source.args.get("alias") else source.this
                column = exp.Column(this=exp.to_identifier(PARTITION_KEY), table=table.copy())
                if lower is not None and lower == upper:
                    query.where(column.eq(lower.isoformat()), append=True, copy=False)
                else:
                    if lower is not None:
                        query.where(
                            exp.GTE(this=column.copy(), expression=exp.Literal.string(lower.isoformat())),
                            append=True, copy=False,
                        )
                    if upper is not None:
                        query.where(
                            exp.LTE(this=column, expression=exp.Literal.string(upper.isoformat())),
                            append=True, copy=False,
                        )
            elif explicit is None or not any(explicit):
                unpruned_scan = True
    if dated_query and unpruned_scan:
        raise ValueError(FILTER_HINT)
