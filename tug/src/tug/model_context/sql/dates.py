"""Interpret date predicates on a table's timestamp column or partition key for partition pruning."""

import re
from datetime import date, time, timedelta

from sqlglot import exp
from sqlglot.optimizer.scope import find_all_in_scope

from ..partitions import parse_iso_date

CLOCK = re.compile(r"[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?")
COMPARISONS = (exp.EQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
DATE_PREDICATES = (*COMPARISONS, exp.Between, exp.In)


def column_reference(
    expression: exp.Expression, name: str, *, timestamp: bool
) -> exp.Column | None:
    """The column called name, also inside DATE(...) or CAST(... AS DATE) for a timestamp."""
    expression = expression.unnest()
    if timestamp and (
        (isinstance(expression, exp.Date) and not expression.args.get("zone"))
        or (isinstance(expression, exp.Cast) and expression.to.this == exp.DataType.Type.DATE)
    ):
        expression = expression.this.unnest()
    if isinstance(expression, exp.Column) and expression.name.lower() == name:
        return expression
    return None


def _literal_day(expression: exp.Expression, *, partition: bool) -> tuple[date, bool] | None:
    expression = expression.unnest()
    if partition:
        return (parse_iso_date(expression.this), True) if expression.is_string else None
    if (
        not isinstance(expression, exp.Cast)
        or not expression.this.is_string
        or expression.to.expressions
    ):
        return None
    kind = expression.to.this
    value = expression.this.this
    if kind == exp.DataType.Type.DATE:
        return parse_iso_date(value), True
    if kind == exp.DataType.Type.TIMESTAMP:
        parts = re.split("[ T]", value, maxsplit=1)
        if len(parts) == 1:
            return parse_iso_date(parts[0]), True
        day, clock = parts
        if CLOCK.fullmatch(clock):
            midnight = time.fromisoformat(clock[:8]) == time.min and not clock[9:].strip("0")
            return parse_iso_date(day), midnight
    return None


def timestamp_bounds(
    predicate: exp.Expression, column: str, alias: str, single_source: bool
) -> tuple[date | None, date | None] | None:
    """The first and last UTC dates that predicate allows for the timestamp column of alias."""
    return _bounds(predicate, column, alias, single_source, partition=False)


def partition_bounds(
    predicate: exp.Expression, key: str, alias: str, single_source: bool
) -> tuple[date | None, date | None] | None:
    """The first and last partition starts that predicate allows for the partition key of alias."""
    return _bounds(predicate, key, alias, single_source, partition=True)


def _bounds(
    predicate: exp.Expression, name: str, alias: str, single_source: bool, *, partition: bool
) -> tuple[date | None, date | None] | None:
    def column(expression: exp.Expression) -> bool:
        ref = column_reference(expression, name, timestamp=not partition)
        return ref is not None and (ref.table.lower() == alias or (not ref.table and single_source))

    predicate = predicate.unnest()
    if isinstance(predicate, (exp.And, exp.Or)):
        left = _bounds(predicate.this, name, alias, single_source, partition=partition)
        right = _bounds(predicate.expression, name, alias, single_source, partition=partition)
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
        if (
            isinstance(predicate, exp.Between)
            and not predicate.args.get("symmetric")
            and column(predicate.this)
        ):
            low = _literal_day(predicate.args["low"], partition=partition)
            high = _literal_day(predicate.args["high"], partition=partition)
            return (low[0], high[0]) if low is not None and high is not None else None
        if isinstance(predicate, exp.In) and column(predicate.this) and predicate.expressions:
            literals = [_literal_day(value, partition=partition) for value in predicate.expressions]
            if all(value is not None for value in literals):
                dates = [value[0] for value in literals if value is not None]
                return min(dates), max(dates)
        if isinstance(predicate, COMPARISONS):
            kind: type[exp.Binary] = type(predicate)
            if column(predicate.this):
                literal = _literal_day(predicate.expression, partition=partition)
            elif column(predicate.expression):
                literal = _literal_day(predicate.this, partition=partition)
                kind = {exp.LT: exp.GT, exp.LTE: exp.GTE, exp.GT: exp.LT, exp.GTE: exp.LTE}.get(
                    kind, kind
                )
            else:
                return None
            if literal is not None:
                value, midnight = literal
                if kind in (exp.GTE, exp.GT):
                    if partition and kind is exp.GT and value < date.max:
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


def is_date_filter(predicate: exp.Expression, timestamp_names: set[str]) -> bool:
    predicate = predicate.unnest()
    if isinstance(predicate, exp.And):
        return is_date_filter(predicate.this, timestamp_names) or is_date_filter(
            predicate.expression, timestamp_names
        )
    if isinstance(predicate, exp.Or):
        return is_date_filter(predicate.this, timestamp_names) and is_date_filter(
            predicate.expression, timestamp_names
        )
    if isinstance(predicate, exp.Not):
        return isinstance(predicate.this.unnest(), COMPARISONS) and is_date_filter(
            predicate.this, timestamp_names
        )
    if not isinstance(predicate, DATE_PREDICATES):
        return False
    if isinstance(predicate, COMPARISONS) and all(
        isinstance(operand.unnest(), exp.Column)
        for operand in (predicate.this, predicate.expression)
    ):
        return False
    return any(
        column.name.lower() in timestamp_names
        for column in find_all_in_scope(predicate, exp.Column)
    )
