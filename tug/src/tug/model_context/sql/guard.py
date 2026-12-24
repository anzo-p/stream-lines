"""Accept one read-only query over the catalog tables, and add its partition filters."""

from collections.abc import Mapping

from sqlglot import exp, parse
from sqlglot.errors import ErrorLevel, ParseError, SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from ..catalog import Catalog
from ..partitions import Partitions
from .partition_filters import Layout, enforce_partition_filters

MAX_RESULT_ROWS = 500_000


def read_only_sql(
    sql: object, catalog: Catalog, published: Mapping[str, Partitions] | None = None
) -> str:
    """The query to send to Athena. Adds partition filters when published partitions are given."""
    if not isinstance(sql, str) or len(sql) > 12_000:
        raise ValueError("The tool expects one SQL query of at most 12,000 characters.")
    names = {table.name for table in catalog.tables}
    allowed = ", ".join(f"{catalog.database}.{name}" for name in sorted(names))
    try:
        statements = parse(sql, read="trino")
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise ValueError("Use one SELECT query.")
        query = statements[0]
        if query.find(exp.Into, exp.Lock, exp.Command):
            raise ValueError("Use a read-only SELECT query.")
        if any(
            data_type.this == exp.DataType.Type.DECIMAL and len(data_type.expressions) < 2
            for data_type in query.find_all(exp.DataType)
        ):
            raise ValueError(
                "DECIMAL without a scale rounds to whole numbers. "
                "Use DOUBLE, or DECIMAL(precision, scale)."
            )

        scans_by_scope = []
        for scope in traverse_scope(query):
            scans = {}
            for alias, (_, source) in scope.selected_sources.items():
                if not isinstance(source, exp.Table):
                    continue
                if (
                    not isinstance(source.this, exp.Identifier)
                    or source.name.lower() not in names
                    or source.db.lower() not in ("", catalog.database)
                    or source.catalog.lower() not in ("", catalog.catalog.lower())
                ):
                    raise ValueError(f"Only these tables can be queried: {allowed}.")
                scans[alias.lower()] = source
            scans_by_scope.append((scope, scans))

        if not any(scans for _, scans in scans_by_scope):
            raise ValueError(f"Query {allowed} to access the equity research data.")

        if published is not None:
            layouts = {
                table.name: Layout(
                    table.name,
                    table.partition_date_column,
                    table.partition_key,
                    published[table.name],
                    bounds_required=table.partition_date_type == "timestamp",
                )
                for table in catalog.tables
            }
            enforce_partition_filters(scans_by_scope, layouts)

        limit = query.args.get("limit")
        if limit is None:
            query = query.limit(MAX_RESULT_ROWS)
        elif (
            not isinstance(limit, exp.Limit)
            or not isinstance(limit.expression, exp.Literal)
            or not limit.expression.is_int
            or int(limit.expression.this) < 1
        ):
            raise ValueError("Use LIMIT with a positive integer.")
        elif int(limit.expression.this) > MAX_RESULT_ROWS:
            limit.set("expression", exp.Literal.number(MAX_RESULT_ROWS))
        return query.sql(dialect="trino", comments=False, unsupported_level=ErrorLevel.RAISE)
    except SqlglotError as error:
        raise ValueError(f"Use valid Athena engine 3 SQL.{_parse_problem(error)}") from error


def _parse_problem(error: SqlglotError) -> str:
    if not isinstance(error, ParseError) or not error.errors:
        return ""
    problem = error.errors[0]
    return f" Line {problem['line']}, column {problem['col']}: {problem['description']}"
