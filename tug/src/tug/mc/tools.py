from .schemas import LATEST_VWAP_INPUT, QUERY_BARS_INPUT


QUERY_BARS_TOOL = "query_bars"
LATEST_VWAP_TOOL = "latest_regular_bar_vwap"


def market_data_tools(table_name):
    return (
        {
            "name": QUERY_BARS_TOOL,
            "description": f"Run a read-only Athena SQL query over {table_name}.",
            "inputSchema": QUERY_BARS_INPUT,
        },
        {
            "name": LATEST_VWAP_TOOL,
            "description": (
                "Return the latest regular-session 30-minute bar's VWAP and UTC start time for one ticker. "
                "Use this tool by itself for a single ticker's latest closing-bar VWAP and time, "
                "including requests for end-of-day VWAP and the time of the bar."
            ),
            "inputSchema": LATEST_VWAP_INPUT,
        },
    )
