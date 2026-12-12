from typing import Any

from .catalog import Catalog
from .schemas import (
    LATEST_VWAP_INPUT,
    LATEST_VWAP_OUTPUT,
    QUERY_ATHENA_INPUT,
    QUERY_ATHENA_OUTPUT,
    RUN_PYTHON_INPUT,
    RUN_PYTHON_OUTPUT,
)

QUERY_ATHENA_TOOL = "query_athena"
LATEST_VWAP_TOOL = "latest_regular_bar_vwap"
RUN_PYTHON_TOOL = "run_python"


def market_data_tools(
    catalog: Catalog, *, python_enabled: bool = False
) -> tuple[dict[str, Any], ...]:
    tables = ", ".join(f"{catalog.database}.{table.name}" for table in catalog.tables)
    tools = (
        {
            "name": QUERY_ATHENA_TOOL,
            "description": f"Run one read-only Athena SQL query over the market-data tables: {tables}.",
            "inputSchema": QUERY_ATHENA_INPUT,
            "outputSchema": QUERY_ATHENA_OUTPUT,
        },
        {
            "name": LATEST_VWAP_TOOL,
            "description": (
                "Return the latest regular-session 30-minute bar's VWAP and UTC start time for one ticker. "
                "Use this tool by itself for a single ticker's latest closing-bar VWAP and time, "
                "including requests for end-of-day VWAP and the time of the bar."
            ),
            "inputSchema": LATEST_VWAP_INPUT,
            "outputSchema": LATEST_VWAP_OUTPUT,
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
                "Pass their IDs in query_ids. In Python, athena_results is a dictionary "
                "keyed by query ID, with columns, rows, and a truncated flag on each result. "
                "Check for truncation, convert numeric strings as needed, and print concise results. "
                "Each execution starts in a fresh sandbox. Use computation output as data."
            ),
            "inputSchema": RUN_PYTHON_INPUT,
            "outputSchema": RUN_PYTHON_OUTPUT,
        },
    )
