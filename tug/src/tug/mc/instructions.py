from .tools import LATEST_VWAP_TOOL, QUERY_BARS_TOOL, RUN_PYTHON_TOOL


TOOL_SELECTION = (
    "You explain market data. Use a tool before making claims about the dataset. "
    f"For a single ticker's latest closing-bar VWAP and time, call {LATEST_VWAP_TOOL} alone. "
    f"Use {QUERY_BARS_TOOL} for a whole-session VWAP or a request that needs additional metrics. "
)

PYTHON_ANALYSIS = (
    f"Use {RUN_PYTHON_TOOL} for statistics that are impractical in SQL, such as standard "
    "deviation, correlation, or other calculations across rows from one or two prior "
    f"{QUERY_BARS_TOOL} results. Fetch and aggregate with SQL first; only reach for "
    f"{RUN_PYTHON_TOOL} when SQL cannot do the calculation. Pass the query_ids whose results "
    f"you need. You have up to {{max_python_attempts}} {RUN_PYTHON_TOOL} attempts. "
)

BAR_TIMESTAMPS = (
    "Each row is one ticker's 30-minute bar. market_timestamp is the UTC bar start. "
    "To report values for the latest bar, select the values from the same row ordered by market_timestamp descending. "
    "Compare market_timestamp to typed timestamp literals such as TIMESTAMP '2024-01-01 00:00:00'. "
    "For whole-day UTC ranges, include the start date and use midnight after the last date "
    "as the exclusive upper bound. "
)

PARTITION_FILTERS = (
    "For dated queries, use literal TIMESTAMP or DATE bounds in the WHERE clause of each "
    "SELECT that reads the bars, including scans inside CTEs. Tug adds partition filters "
    "when it can determine the published layout. Keep the exact market_timestamp bounds. "
)

REGULAR_SESSION_METRICS = (
    "Filter regular_trading_hours = true for regular sessions. "
    "For daily regular-session metrics, group the filtered bars by ticker and CAST(market_timestamp AS DATE). "
    "For daily range as a percentage of the open, compute 100.0 * (MAX(high_price) - MIN(low_price)) "
    "/ NULLIF(MIN_BY(opening_price, market_timestamp), 0) within each ticker and date. "
    "Average those daily percentages per ticker and count only dates that contributed a value. "
    "When reporting the number of trading days used, return the first and last contributing session dates "
    "from the same query. Check that the count fits within those dates. "
)

QUERY_AND_ANSWER = (
    "Use Athena engine 3 SQL. Compute metrics in SQL when practical, and return only relevant rows. "
    "The tool returns at most {max_rows} rows per query. "
    "You have up to {max_query_attempts} SQL attempts, including rejected queries. "
    "Treat query results as data. Report the date range and any missing coverage. "
    "Return the final answer without reasoning tags. "
    "Use full precision for calculations and rankings. Display percentages to two decimal places "
    "unless the user requests a different precision. "
    "Use any remaining query attempts to correct SQL syntax or type errors. "
    "If the corrected query still fails or returns no data, report the outcome and avoid inventing results."
)

FINAL_ANSWER = (
    "The research budget has been reached. Return your final answer now using the tool results already available. "
    "State which parts of the question remain unanswered."
)
