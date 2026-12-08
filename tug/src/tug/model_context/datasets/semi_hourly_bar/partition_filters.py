"""Check and apply partition filters to each physical bars scan."""

from datetime import date
from typing import cast

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, find_all_in_scope

from .date_predicates import TIMESTAMP, column_reference, date_bounds, is_date_filter
from .partitions import PARTITION_KEY, BarPartitions

FILTER_HINT = (
    "For every bars scan in this dated query, put literal DATE or UTC TIMESTAMP bounds "
    "on market_timestamp inside the SELECT that reads the bars, or put literal "
    "YYYY-MM-DD partition_start bounds in its WHERE clause."
)


def enforce_partition_filters(
    scopes: list[tuple[Scope, dict[str, exp.Table]]], partitions: BarPartitions
) -> None:
    # Recognize simple aliases of the timestamp in outer WHERE clauses as well.
    timestamp_names = {TIMESTAMP}
    for scope, _ in scopes:
        for value in scope.expression.args.get("expressions", ()):
            if isinstance(value, exp.Alias) and any(
                column_reference(value.this, name) for name in timestamp_names
            ):
                timestamp_names.add(value.alias.lower())

    dated_query = False
    unpruned_scan = False
    for scope, scans in scopes:
        query = scope.expression
        where = query.args.get("where")
        filters = [where.this] if where is not None else []
        filters.extend(
            join.args["on"] for join in query.args.get("joins", ()) if join.args.get("on")
        )
        filters.extend(
            node.expression.this if isinstance(node.expression, exp.Where) else node.expression
            for node in find_all_in_scope(query, exp.Filter)
        )
        dated_query = dated_query or any(
            is_date_filter(predicate, timestamp_names) for predicate in filters
        )
        single_source = len(scope.selected_sources) == 1
        for alias, source in scans.items():
            explicit = (
                date_bounds(where.this, PARTITION_KEY, alias, single_source)
                if where is not None
                else None
            )
            bounds = (
                date_bounds(where.this, TIMESTAMP, alias, single_source)
                if where is not None
                else None
            )
            if partitions.first is not None and bounds is not None and any(bounds):
                lower, upper = [
                    partitions.start_of(day) if day is not None else None for day in bounds
                ]
                if explicit is not None:
                    first = max(lower or partitions.first, partitions.first)
                    # A published layout has both endpoints.
                    latest = cast(date, partitions.latest)
                    last = min(upper or latest, latest)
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
                            exp.GTE(
                                this=column.copy(), expression=exp.Literal.string(lower.isoformat())
                            ),
                            append=True,
                            copy=False,
                        )
                    if upper is not None:
                        query.where(
                            exp.LTE(this=column, expression=exp.Literal.string(upper.isoformat())),
                            append=True,
                            copy=False,
                        )
            elif explicit is None or not any(explicit):
                unpruned_scan = True
    if dated_query and unpruned_scan:
        raise ValueError(FILTER_HINT)
