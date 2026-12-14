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
        "Latest regular-session 30-minute bar of one ticker: its UTC start time, close and VWAP. "
        "The latest session can be days ago, so read the last ten days, not only today. Only when "
        "the question names a past date, use that date and the day after it as the bounds",
        {"prices": PRICES},
        """SELECT market_timestamp, closing_price, volume_weighted_avg_price
FROM {prices}
WHERE ticker = 'NVDA' AND regular_trading_hours = true
  AND market_timestamp >= DATE '{recent}' AND market_timestamp < DATE '{day_after_end}'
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
        "include the first day's own move, start from the session before it. The index works the "
        "same way in its own table",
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
        "Daily close-to-close returns of one ticker: their number, average and sample standard "
        "deviation (volatility). The first day only gives the close that the next one starts from",
        {"daily": DAILY},
        """WITH returns AS (
  SELECT market_timestamp, 100.0 * (price_change_close
    / LAG(price_change_close) OVER (ORDER BY market_timestamp) - 1) AS return_pct
  FROM {daily}
  WHERE ticker = 'NVDA'
    AND market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
)
SELECT COUNT(return_pct) AS returns, AVG(return_pct) AS avg_return_pct,
  STDDEV_SAMP(return_pct) AS stddev_pct,
  MIN(market_timestamp) AS from_close_of, MAX(market_timestamp) AS to_close_of
FROM returns""",
    ),
    Recipe(
        "Biggest gainers of the latest session from close to close, against the index. LAG needs the "
        "previous session, so for a given day also read the ten days before it, and filter the day "
        "only in the outer SELECT",
        {"daily": DAILY, "index": INDEX},
        """WITH changes AS (
  SELECT ticker, company, market_timestamp, 100.0 * (price_change_close / LAG(price_change_close)
    OVER (PARTITION BY ticker ORDER BY market_timestamp) - 1) AS change_pct
  FROM {daily}
  WHERE market_timestamp >= DATE '{recent}' AND market_timestamp < DATE '{day_after_end}'
), index_changes AS (
  SELECT market_timestamp, 100.0 * (price_change_close / LAG(price_change_close)
    OVER (ORDER BY market_timestamp) - 1) AS change_pct
  FROM {index}
  WHERE market_timestamp >= DATE '{recent}' AND market_timestamp < DATE '{day_after_end}'
)
SELECT c.ticker, c.company, c.market_timestamp AS session_date, c.change_pct,
  i.change_pct AS index_change_pct
FROM changes c
JOIN index_changes i ON i.market_timestamp = c.market_timestamp
WHERE c.market_timestamp = (SELECT MAX(market_timestamp) FROM index_changes)
  AND c.change_pct IS NOT NULL
ORDER BY c.change_pct DESC
LIMIT 10""",
    ),
    Recipe(
        "Which companies drove the index over the dates: each one's contribution in percentage "
        "points, and the index's own change, which all contributions add up to. It goes from "
        "average price to average price, as the index itself does. For the biggest drags, order "
        "ascending",
        {"daily": DAILY, "index": INDEX},
        """WITH members AS (
  SELECT ticker, company, market_timestamp, price_change_avg / prev_price_change_avg - 1 AS change,
    COUNT(*) OVER (PARTITION BY market_timestamp) AS members
  FROM {daily}
  WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
    AND price_change_avg <> prev_price_change_avg
), index_days AS (
  SELECT market_timestamp, prev_price_change_avg AS index_before,
    FIRST_VALUE(prev_price_change_avg) OVER (ORDER BY market_timestamp) AS index_start,
    100.0 * (MAX_BY(price_change_avg, market_timestamp) OVER ()
      / MIN_BY(prev_price_change_avg, market_timestamp) OVER () - 1) AS index_change_pct
  FROM {index}
  WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
)
SELECT m.ticker, m.company,
  SUM(100.0 * i.index_before * m.change / m.members / i.index_start) AS contribution_pct_points,
  MAX(i.index_change_pct) AS index_change_pct
FROM members m
JOIN index_days i ON i.market_timestamp = m.market_timestamp
GROUP BY m.ticker, m.company
ORDER BY contribution_pct_points DESC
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
