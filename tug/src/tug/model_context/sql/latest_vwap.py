"""The latest regular-session VWAP of one ticker, from the 30-minute prices."""

import re
from datetime import date

from ..catalog import Catalog

SEMI_HOURLY_PRICES = "securities-semi-hourly-prices"


def latest_regular_bar_vwap_sql(
    catalog: Catalog, ticker: object, *, partition: date | None = None
) -> tuple[str, str]:
    if not isinstance(ticker, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,14}", ticker):
        raise ValueError("Provide one ticker symbol, such as NVDA.")
    ticker = ticker.upper()
    table = catalog.dataset(SEMI_HOURLY_PRICES)
    sql = (
        "SELECT market_timestamp, MIN(volume_weighted_avg_price) AS vwap, "
        "MAX(volume_weighted_avg_price) AS max_vwap "
        f"FROM {catalog.database}.{table.name} "
        f"WHERE ticker = '{ticker}' AND regular_trading_hours = true"
    )
    if partition is not None:
        sql += f" AND {table.partition_key} = '{partition.isoformat()}'"
    return ticker, sql + " GROUP BY market_timestamp ORDER BY market_timestamp DESC LIMIT 1"
