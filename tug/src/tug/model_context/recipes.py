"""Example queries for common questions. The tests run each one through Tug's own SQL guard."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta

from .catalog import Catalog

PRICES = "securities-semi-hourly-prices"
DAILY = "securities-daily-change-regular-hours"
INDEX = "index-daily-change-regular-hours"


@dataclass(frozen=True)
class Recipe:
    question: str
    # Name in the SQL template -> dataset id.
    datasets: dict[str, str]
    sql: str


RECIPES = (
    Recipe(
        "Latest regular-session 30-minute bar of one ticker: its UTC start time, close and VWAP",
        {"prices": PRICES},
        """SELECT market_timestamp, closing_price, volume_weighted_avg_price
FROM {prices}
WHERE ticker = 'NVDA' AND regular_trading_hours = true AND market_timestamp >= DATE '{recent}'
ORDER BY market_timestamp DESC
LIMIT 1""",
    ),
    Recipe(
        "Daily regular-session open, high, low, close and VWAP in dollars",
        {"prices": PRICES},
        """SELECT CAST(market_timestamp AS DATE) AS session_date,
  MIN_BY(opening_price, market_timestamp) AS open, MAX(high_price) AS high,
  MIN(low_price) AS low, MAX_BY(closing_price, market_timestamp) AS close,
  SUM(total_trading_value) / SUM(total_trading_value / volume_weighted_avg_price) AS vwap
FROM {prices}
WHERE ticker = 'NVDA' AND regular_trading_hours = true
  AND market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
GROUP BY CAST(market_timestamp AS DATE)
ORDER BY session_date""",
    ),
    Recipe(
        "Average daily range as a percentage of the open, ranked over tickers",
        {"prices": PRICES},
        """WITH sessions AS (
  SELECT ticker, CAST(market_timestamp AS DATE) AS session_date,
    100.0 * (MAX(high_price) - MIN(low_price)) / MIN_BY(opening_price, market_timestamp) AS range_pct
  FROM {prices}
  WHERE regular_trading_hours = true
    AND market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
  GROUP BY ticker, CAST(market_timestamp AS DATE)
)
SELECT ticker, AVG(range_pct) AS avg_range_pct, COUNT(*) AS sessions,
  MIN(session_date) AS first_session, MAX(session_date) AS last_session
FROM sessions
GROUP BY ticker
ORDER BY avg_range_pct DESC
LIMIT 10""",
    ),
    Recipe(
        "Move outside regular hours: first pre-market and last after-hours price per New York date. "
        "Evening bars can fall on the next UTC date, so read one day more and filter by New York date",
        {"prices": PRICES},
        """WITH bars AS (
  SELECT at_timezone(with_timezone(market_timestamp, 'UTC'), 'America/New_York') AS new_york_time,
    opening_price, closing_price
  FROM {prices}
  WHERE ticker = 'NVDA' AND regular_trading_hours = false
    AND market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{day_after_end}'
)
SELECT CAST(new_york_time AS DATE) AS new_york_date,
  MIN_BY(opening_price, new_york_time)
    FILTER (WHERE HOUR(new_york_time) BETWEEN 4 AND 9) AS pre_market_open,
  MAX_BY(closing_price, new_york_time)
    FILTER (WHERE HOUR(new_york_time) BETWEEN 13 AND 19) AS after_hours_close
FROM bars
WHERE CAST(new_york_time AS DATE) >= DATE '{start}' AND CAST(new_york_time AS DATE) < DATE '{end}'
GROUP BY CAST(new_york_time AS DATE)
ORDER BY new_york_date""",
    ),
    Recipe(
        "Returns of all tickers from the first close to the last close in the dates, ranked. To "
        "include the first day's own move, start from the session before it",
        {"daily": DAILY},
        """SELECT ticker, 100.0 * (MAX_BY(price_change_close, market_timestamp)
    / MIN_BY(price_change_close, market_timestamp) - 1) AS return_pct,
  MIN(market_timestamp) AS from_close_of, MAX(market_timestamp) AS to_close_of
FROM {daily}
WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
GROUP BY ticker
ORDER BY return_pct DESC
LIMIT 10""",
    ),
    Recipe(
        "Biggest gainers of the latest session, against the index",
        {"daily": DAILY, "index": INDEX},
        """WITH latest AS (
  SELECT MAX(market_timestamp) AS session_date FROM {index} WHERE market_timestamp >= DATE '{recent}'
)
SELECT d.ticker, d.company, d.market_timestamp AS session_date,
  100.0 * (d.price_change_avg / d.prev_price_change_avg - 1) AS change_pct,
  100.0 * (i.price_change_avg / i.prev_price_change_avg - 1) AS index_change_pct
FROM {daily} d
JOIN {index} i ON i.market_timestamp = d.market_timestamp
JOIN latest ON latest.session_date = d.market_timestamp
WHERE d.market_timestamp >= DATE '{recent}' AND i.market_timestamp >= DATE '{recent}'
ORDER BY change_pct DESC
LIMIT 10""",
    ),
)


def example_queries(catalog: Catalog, today: date) -> Iterator[tuple[str, str]]:
    """The question and SQL of every recipe whose tables are in the catalog."""
    names = {table.dataset_id: f"{catalog.database}.{table.name}" for table in catalog.tables}
    dates = {
        "start": today - timedelta(days=30),
        "end": today,
        "day_after_end": today + timedelta(days=1),
        "recent": today - timedelta(days=10),
    }
    for recipe in RECIPES:
        if names.keys() >= set(recipe.datasets.values()):
            tables = {name: names[dataset_id] for name, dataset_id in recipe.datasets.items()}
            yield recipe.question, recipe.sql.format(**tables, **dates)
