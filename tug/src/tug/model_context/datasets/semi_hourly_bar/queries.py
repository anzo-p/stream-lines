"""Build and validate Athena SQL for semi-hourly bars."""

import re
from datetime import date

from sqlglot import exp, parse
from sqlglot.errors import ErrorLevel, SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from ...partitions import Partitions
from .date_predicates import PARTITION_KEY
from .partition_filters import enforce_partition_filters

CATALOG = "AwsDataCatalog"
MAX_ROWS = 100


def latest_regular_bar_vwap_sql(
    database: str, table: str, ticker: object, *, partition: date | None = None
) -> tuple[str, str]:
    if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,14}", ticker):
        raise ValueError("Provide one ticker symbol, such as NVDA.")
    ticker = ticker.upper()
    sql = (
        "SELECT market_timestamp, MIN(volume_weighted_avg_price) AS vwap, "
        "MAX(volume_weighted_avg_price) AS max_vwap "
        f"FROM {database}.{table} "
        f"WHERE ticker = '{ticker}' AND regular_trading_hours = true"
    )
    if partition is not None:
        sql += f" AND {PARTITION_KEY} = '{partition.isoformat()}'"
    return ticker, sql + " GROUP BY market_timestamp ORDER BY market_timestamp DESC LIMIT 1"


def read_only_sql(
    sql: object, database: str, table: str, *, partitions: Partitions | None = None
) -> str:
    if not isinstance(sql, str) or len(sql) > 12_000:
        raise ValueError("The tool expects one SQL query of at most 12,000 characters.")
    try:
        statements = parse(sql, read="trino")
        if len(statements) != 1 or not isinstance(statements[0], exp.Query):
            raise ValueError("Use one SELECT query.")
        query = statements[0]
        if query.find(exp.Into, exp.Lock, exp.Command):
            raise ValueError("Use a read-only SELECT query.")

        found_table = False
        scans_by_scope = []
        for scope in traverse_scope(query):
            scans = {}
            for alias, (_, source) in scope.selected_sources.items():
                if not isinstance(source, exp.Table):
                    continue
                if (
                    not isinstance(source.this, exp.Identifier)
                    or source.name.lower() != table
                    or source.db.lower() not in ("", database)
                    or source.catalog.lower() not in ("", CATALOG.lower())
                ):
                    raise ValueError(f"Only {database}.{table} can be queried.")
                scans[alias.lower()] = source
                found_table = True
            scans_by_scope.append((scope, scans))

        if not found_table:
            raise ValueError(f"Query {database}.{table} to access market data.")

        if partitions is not None:
            enforce_partition_filters(scans_by_scope, partitions)

        limit = query.args.get("limit")
        if limit is None:
            query = query.limit(MAX_ROWS)
        elif (
            not isinstance(limit, exp.Limit)
            or not isinstance(limit.expression, exp.Literal)
            or not limit.expression.is_int
            or int(limit.expression.this) < 1
        ):
            raise ValueError("Use LIMIT with a positive integer.")
        elif int(limit.expression.this) > MAX_ROWS:
            limit.set("expression", exp.Literal.number(MAX_ROWS))
        return query.sql(dialect="trino", comments=False, unsupported_level=ErrorLevel.RAISE)
    except SqlglotError as error:
        raise ValueError("Use valid Athena engine 3 SQL.") from error
