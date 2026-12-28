from typing import Any

from .catalog import Catalog
from .schemas import (
    QUERY_ATHENA_INPUT,
    QUERY_ATHENA_OUTPUT,
    RUN_PYTHON_INPUT,
    RUN_PYTHON_OUTPUT,
)

QUERY_ATHENA_TOOL = "query_athena"
RUN_PYTHON_TOOL = "run_python"


def equity_research_tools(
    catalog: Catalog, *, python_enabled: bool = False
) -> tuple[dict[str, Any], ...]:
    tables = ", ".join(f"{catalog.database}.{table.name}" for table in catalog.tables)
    tools = (
        {
            "name": QUERY_ATHENA_TOOL,
            "description": (
                f"Run one read-only Athena SQL query over the equity research tables: {tables}. "
                "Returns columns, rows in column order, a query_id and truncated, which is true "
                "when the result has more rows than the ones returned. Every value is a string or null, also numbers and dates."
            ),
            "inputSchema": QUERY_ATHENA_INPUT,
            "outputSchema": QUERY_ATHENA_OUTPUT,
        },
    )
    if not python_enabled:
        return tools
    return (
        *tools,
        {
            "name": RUN_PYTHON_TOOL,
            "description": (
                f"Run Python for statistical analysis of one or two {QUERY_ATHENA_TOOL} results from this request. "
                "Pass their IDs in query_ids. In Python, athena_results is a dictionary of pandas "
                f"DataFrames keyed by query ID. Each holds every row of the result, also when "
                f"{QUERY_ATHENA_TOOL} returned truncated true. Numbers are numeric, nulls are NaN, "
                "and dates and timestamps are strings. Print only the numbers the answer "
                "needs, such as totals, rankings or a few rows, rounded. Never print whole "
                "DataFrames: long output is cut off. "
                "Each execution starts in a fresh sandbox. Use computation output as data."
            ),
            "inputSchema": RUN_PYTHON_INPUT,
            "outputSchema": RUN_PYTHON_OUTPUT,
        },
    )
