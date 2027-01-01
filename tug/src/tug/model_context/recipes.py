"""Example queries for common questions. The tests run each one through Tug's own SQL guard."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta

from .catalog import Catalog
from .guidance import Guidance

PRICES = "securities-semi-hourly-prices"
DAILY = "securities-daily-change-regular-hours"
INDEX = "index-daily-change-regular-hours-cap-weight"
INCOME = "company-income-statements"
BALANCE = "company-balance-sheets"
CASH_FLOWS = "company-cash-flows"
ECONOMIC = "economic-series-daily"


@dataclass(frozen=True)
class Recipe:
    question: str
    # Name in the SQL template -> dataset id.
    datasets: dict[str, str]
    sql: str
    # It teaches the choice of an indicator more than how to query, so only guided answers see it.
    guided_only: bool = False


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
        guided_only=True,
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
        "include the first day's own move, start from the session before it. Both indexes work "
        "the same way in their own tables",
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
        guided_only=True,
    ),
    Recipe(
        "Biggest gainers of the latest session from close to close, against the cap-weight "
        "index. LAG needs the previous session, so for a given day also read the ten days before "
        "it, and filter the day only in the outer SELECT",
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
        "Which companies drove the cap-weight index over the dates: each one's contribution in "
        "percentage points, and the index's own change, which all contributions add up to. It "
        "goes from close to close, as the index itself does, and weighs each company by its "
        "weight_in_cap_index. For the biggest drags, order ascending",
        {"daily": DAILY, "index": INDEX},
        """WITH members AS (
  SELECT ticker, company, market_timestamp,
    weight_in_cap_index * (price_change_close / prev_price_change_close - 1) AS weighted_change
  FROM {daily}
  WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
    AND weight_in_cap_index > 0
), index_days AS (
  SELECT market_timestamp, prev_price_change_close AS index_before,
    FIRST_VALUE(prev_price_change_close) OVER (ORDER BY market_timestamp) AS index_start,
    100.0 * (MAX_BY(price_change_close, market_timestamp) OVER ()
      / MIN_BY(prev_price_change_close, market_timestamp) OVER () - 1) AS index_change_pct
  FROM {index}
  WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{end}'
)
SELECT m.ticker, m.company,
  SUM(100.0 * i.index_before * m.weighted_change / i.index_start) AS contribution_pct_points,
  MAX(i.index_change_pct) AS index_change_pct
FROM members m
JOIN index_days i ON i.market_timestamp = m.market_timestamp
GROUP BY m.ticker, m.company
ORDER BY contribution_pct_points DESC
LIMIT 10""",
    ),
    Recipe(
        "Quarterly revenue, net income and net margin of one company, newest first. Always filter "
        "by fiscal_period_type: an annual row has the same fiscal_date_ending as the last quarter "
        "of its year",
        {"income": INCOME},
        """SELECT fiscal_date_ending, total_revenue, net_income,
  100.0 * net_income / total_revenue AS net_margin_pct
FROM {income}
WHERE ticker = 'MSFT' AND fiscal_period_type = 'quarterly'
  AND fiscal_date_ending >= DATE '{three_years_ago}'
ORDER BY fiscal_date_ending DESC
LIMIT 8""",
    ),
    Recipe(
        "Revenue growth in each company's latest fiscal year, ranked, with free cash flow: "
        "operating_cashflow minus capital_expenditures. Join statements on ticker, "
        "fiscal_period_type and fiscal_date_ending, with date bounds on each",
        {"income": INCOME, "cash_flows": CASH_FLOWS},
        """WITH annual AS (
  SELECT ticker, company, fiscal_date_ending, total_revenue,
    LAG(total_revenue) OVER (PARTITION BY ticker ORDER BY fiscal_date_ending) AS previous_revenue,
    ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY fiscal_date_ending DESC) AS newest_first
  FROM {income}
  WHERE fiscal_period_type = 'annual' AND fiscal_date_ending >= DATE '{three_years_ago}'
), cash AS (
  SELECT ticker, fiscal_date_ending, operating_cashflow - capital_expenditures AS free_cash_flow
  FROM {cash_flows}
  WHERE fiscal_period_type = 'annual' AND fiscal_date_ending >= DATE '{three_years_ago}'
)
SELECT a.ticker, a.company, a.fiscal_date_ending,
  100.0 * (a.total_revenue / a.previous_revenue - 1) AS revenue_growth_pct, c.free_cash_flow
FROM annual a
LEFT JOIN cash c ON c.ticker = a.ticker AND c.fiscal_date_ending = a.fiscal_date_ending
WHERE a.newest_first = 1 AND a.previous_revenue IS NOT NULL
ORDER BY revenue_growth_pct DESC
LIMIT 10""",
    ),
    Recipe(
        "Liabilities against shareholder equity at each fiscal year end of one company. A balance "
        "sheet describes one day, so never add its rows together",
        {"balance": BALANCE},
        """SELECT fiscal_date_ending, total_liabilities, total_shareholder_equity,
  total_liabilities / total_shareholder_equity AS liabilities_to_equity
FROM {balance}
WHERE ticker = 'TSLA' AND fiscal_period_type = 'annual'
  AND fiscal_date_ending >= DATE '{three_years_ago}'
ORDER BY fiscal_date_ending""",
    ),
    Recipe(
        "Price to earnings of one company: the latest regular-session close against the earnings "
        "per share of the last four fiscal quarters, each quarter's net_income divided by its "
        "common_stock_shares_outstanding. Statements cover the whole company, so join them to the "
        "prices on company",
        {"prices": PRICES, "income": INCOME, "balance": BALANCE},
        """WITH latest_close AS (
  SELECT company, MAX(market_timestamp) AS bar_start,
    MAX_BY(closing_price, market_timestamp) AS close
  FROM {prices}
  WHERE ticker = 'MSFT' AND regular_trading_hours = true
    AND market_timestamp >= DATE '{recent}' AND market_timestamp < DATE '{day_after_end}'
  GROUP BY company
), quarters AS (
  SELECT i.company, i.fiscal_date_ending,
    i.net_income / b.common_stock_shares_outstanding AS earnings_per_share,
    ROW_NUMBER() OVER (PARTITION BY i.company ORDER BY i.fiscal_date_ending DESC) AS newest_first
  FROM {income} i
  JOIN {balance} b ON b.ticker = i.ticker AND b.fiscal_period_type = i.fiscal_period_type
    AND b.fiscal_date_ending = i.fiscal_date_ending
  WHERE i.fiscal_period_type = 'quarterly'
    AND i.fiscal_date_ending >= DATE '{three_years_ago}'
    AND b.fiscal_date_ending >= DATE '{three_years_ago}'
)
SELECT c.bar_start, c.close, SUM(q.earnings_per_share) AS earnings_per_share,
  c.close / SUM(q.earnings_per_share) AS price_to_earnings, COUNT(*) AS quarters,
  MIN(q.fiscal_date_ending) AS first_quarter_end, MAX(q.fiscal_date_ending) AS last_quarter_end
FROM latest_close c
JOIN quarters q ON q.company = c.company AND q.newest_first <= 4
GROUP BY c.bar_start, c.close""",
    ),
    Recipe(
        "The cap-weight index's daily close next to every economic series. Pivot the economic "
        "series to one column per series, and join them to the index's sessions, so that only "
        "trading days remain. Keep only the series the question needs. FRED's newest dates can be "
        "a day or two behind, so the newest sessions can have empty values: for those, use each "
        "series' latest earlier value",
        {"index": INDEX, "economic": ECONOMIC},
        """WITH series AS (
  SELECT market_timestamp,
{series_pivot}
  FROM {economic}
  WHERE market_timestamp >= DATE '{start}' AND market_timestamp < DATE '{day_after_end}'
  GROUP BY market_timestamp
)
SELECT CAST(i.market_timestamp AS DATE) AS session_date, i.price_change_close AS index_close,
  {series_columns}
FROM {index} i
LEFT JOIN series s ON s.market_timestamp = i.market_timestamp
WHERE i.market_timestamp >= DATE '{start}' AND i.market_timestamp < DATE '{day_after_end}'
ORDER BY session_date""",
    ),
)


def example_queries(
    catalog: Catalog, today: date, guidance: Guidance = Guidance.GUIDED
) -> Iterator[tuple[str, str]]:
    """The question and SQL of every recipe whose tables are in the catalog, in the guidance's
    mode."""
    names = {table.dataset_id: f"{catalog.database}.{table.name}" for table in catalog.tables}
    dates = {
        "start": today - timedelta(days=30),
        "end": today,
        "day_after_end": today + timedelta(days=1),
        "recent": today - timedelta(days=10),
        "three_years_ago": date(today.year - 3, 1, 1),
    }
    series = _economic_series(catalog) if ECONOMIC in names else {}
    for recipe in RECIPES:
        if recipe.guided_only and guidance is not Guidance.GUIDED:
            continue
        if names.keys() >= set(recipe.datasets.values()):
            tables = {name: names[dataset_id] for name, dataset_id in recipe.datasets.items()}
            yield recipe.question, recipe.sql.format(**tables, **dates, **series)


def _economic_series(catalog: Catalog) -> dict[str, str]:
    """A pivot of every series the economic schema lists, one column each, so that the example
    favours none of them and shows a new series as soon as the schema lists it."""
    series_ids = next(
        column.allowed_values
        for column in catalog.dataset(ECONOMIC).columns
        if column.name == "series_id"
    )
    return {
        "series_pivot": ",\n".join(
            f"    MAX(CASE WHEN series_id = '{series_id}' THEN value END) AS {series_id.lower()}"
            for series_id in series_ids
        ),
        "series_columns": ", ".join(f"s.{series_id.lower()}" for series_id in series_ids),
    }
