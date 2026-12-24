"""Check and apply partition filters to each physical table scan."""

from dataclasses import dataclass
from datetime import date

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, find_all_in_scope

from ..partitions import Partitions
from .dates import column_reference, date_column_bounds, is_date_filter, partition_bounds


@dataclass(frozen=True)
class Layout:
    """How one table is partitioned: by the UTC date of one column, under its partition key."""

    table: str
    partition_date_column: str
    partition_key: str
    partitions: Partitions
    bounds_required: bool


def enforce_partition_filters(
    scopes: list[tuple[Scope, dict[str, exp.Table]]], layouts: dict[str, Layout]
) -> None:
    """Adds partition filters to every scan with date bounds. Rejects a dated query in which a scan
    of a table that requires bounds has none, so no such scan reads every partition."""
    # Recognize simple aliases of each date column in outer WHERE clauses as well.
    date_columns = {layout.partition_date_column for layout in layouts.values()}
    for scope, _ in scopes:
        for value in scope.expression.args.get("expressions", ()):
            if isinstance(value, exp.Alias) and any(
                column_reference(value.this, name, date_column=True) for name in date_columns
            ):
                date_columns.add(value.alias.lower())

    dated_query = False
    unpruned: Layout | None = None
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
            is_date_filter(predicate, date_columns) for predicate in filters
        )
        single_source = len(scope.selected_sources) == 1
        for alias, source in scans.items():
            layout = layouts[source.name.lower()]
            if where is None or not _prune(query, where.this, alias, source, layout, single_source):
                explicit = (
                    partition_bounds(where.this, layout.partition_key, alias, single_source)
                    if where is not None
                    else None
                )
                if layout.bounds_required and (explicit is None or not any(explicit)):
                    unpruned = unpruned or layout
    if dated_query and unpruned is not None:
        raise ValueError(
            f"For every scan of {unpruned.table} in this dated query, put literal DATE or UTC "
            f"TIMESTAMP bounds on {unpruned.partition_date_column} inside the SELECT that reads it, or put "
            f"literal YYYY-MM-DD {unpruned.partition_key} bounds in its WHERE clause."
        )


def _prune(
    query: exp.Select,
    where: exp.Expression,
    alias: str,
    source: exp.Table,
    layout: Layout,
    single_source: bool,
) -> bool:
    """Adds the partition filter that the scan's timestamp bounds imply. False without bounds."""
    bounds = date_column_bounds(where, layout.partition_date_column, alias, single_source)
    if bounds is None or not any(bounds):
        return False
    partitions = layout.partitions
    lower, upper = [partitions.start_of(day) if day is not None else None for day in bounds]

    explicit = partition_bounds(where, layout.partition_key, alias, single_source)
    if explicit is not None:
        first = max(lower or partitions.first, partitions.first)
        last = min(upper or partitions.latest, partitions.latest)
        if first <= last and (
            (explicit[0] is not None and explicit[0] > first)
            or (explicit[1] is not None and explicit[1] < last)
        ):
            raise ValueError(
                f"The {layout.partition_key} filter excludes a partition in the "
                f"{layout.partition_date_column} range. Use the literal {layout.partition_date_column} bounds "
                "and let Tug add the partition filter."
            )
        if explicit == (lower, upper):
            return True

    table = source.args["alias"].this if source.args.get("alias") else source.this
    column = exp.Column(this=exp.to_identifier(layout.partition_key), table=table.copy())
    if lower is not None and lower == upper:
        query.where(column.eq(lower.isoformat()), append=True, copy=False)
        return True
    for day, comparison in ((lower, exp.GTE), (upper, exp.LTE)):
        if day is not None:
            query.where(_compare(comparison, column.copy(), day), append=True, copy=False)
    return True


def _compare(comparison: type[exp.Binary], column: exp.Column, day: date) -> exp.Binary:
    return comparison(this=column, expression=exp.Literal.string(day.isoformat()))
