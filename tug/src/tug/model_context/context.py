from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from . import instructions
from .catalog import Catalog, Table
from .partitions import Partitions
from .schemas import describe_columns
from .tools import RUN_PYTHON_TOOL

PERIODS = {"MONTHS": "calendar month", "YEARS": "calendar year"}


def market_data_context(
    catalog: Catalog,
    published: Mapping[str, Partitions],
    *,
    tools: Sequence[dict[str, Any]],
    max_rows: int,
    max_query_attempts: int,
    max_python_attempts: int | None = None,
    today: date | None = None,
) -> str:
    today = today or datetime.now(timezone.utc).date()
    python_context = (
        instructions.python_analysis(max_python_attempts)
        if any(tool["name"] == RUN_PYTHON_TOOL for tool in tools)
        else ""
    )
    tables = "".join(
        _describe(catalog.database, table, published[table.name]) for table in catalog.tables
    )
    return (
        f"{instructions.TOOL_SELECTION}"
        f"{python_context}"
        f"The tables are: {tables}"
        f"{instructions.TIMESTAMPS}"
        f"Today's UTC date is {today.isoformat()}. {instructions.PARTITION_FILTERS}"
        f"{instructions.REGULAR_SESSION_METRICS}"
        f"{instructions.QUERY_AND_ANSWER.format(max_rows=max_rows, max_query_attempts=max_query_attempts)}"
    )


def _describe(database: str, table: Table, partitions: Partitions) -> str:
    columns = [(column.name, column.glue_type) for column in table.columns]
    columns.append((table.partition_key, "string"))
    period = partitions.period
    span = PERIODS.get(period.unit, f"{period.length} days")
    return (
        f"{database}.{table.name}, with columns {describe_columns(columns)}. {table.grain} "
        f"{table.timestamp}: {table.timestamp_semantics} "
        f"The published {table.partition_key} keys are YYYY-MM-DD strings from {partitions.first} "
        f"through {partitions.latest}, one per {span}. "
    )
