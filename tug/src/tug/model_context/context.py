from collections.abc import Sequence
from datetime import date, datetime, timezone
from typing import Any

from . import instructions
from .datasets.semi_hourly_bar.partitions import BarPartitions
from .schemas import describe_columns
from .tools import RUN_PYTHON_TOOL


def market_data_context(
    table_name: str,
    columns: Sequence[tuple[str, str]],
    partitions: BarPartitions | None,
    *,
    tools: Sequence[dict[str, Any]],
    max_rows: int,
    max_query_attempts: int,
    max_python_attempts: int | None = None,
    today: date | None = None,
) -> str:
    partition_context = ""
    if partitions is not None:
        today = today or datetime.now(timezone.utc).date()
        partition_context = (
            f"Today's UTC date is {today.isoformat()}. {instructions.PARTITION_FILTERS}"
        )
        if partitions.first is not None:
            partition_context += (
                f"The published partition_start keys are YYYY-MM-DD strings from {partitions.first} "
                f"through {partitions.latest}. "
            )
    python_context = (
        instructions.python_analysis(max_python_attempts)
        if any(tool["name"] == RUN_PYTHON_TOOL for tool in tools)
        else ""
    )
    return (
        f"{instructions.TOOL_SELECTION}"
        f"{python_context}"
        f"The only table is {table_name}, with columns {describe_columns(columns)}. "
        f"{instructions.BAR_TIMESTAMPS}"
        f"{partition_context}"
        f"{instructions.REGULAR_SESSION_METRICS}"
        f"{instructions.QUERY_AND_ANSWER.format(max_rows=max_rows, max_query_attempts=max_query_attempts)}"
    )
