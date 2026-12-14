"""The questions, each with the DuckDB query that gives its answer.

DuckDB runs in New York time, so market_timestamp::DATE is the New York date of a bar. The daily and
index tables hold UTC midnights, so there the date comes from timezone('UTC', market_timestamp).

The queries read the 30-minute prices wherever they can, not the table Tug is expected to choose.
"""

from dataclasses import dataclass

TWO_DECIMALS = "Give numbers to two decimal places."
SIGNED = "Give percentages to two decimal places, with a minus sign if negative."

SESSIONS = """WITH sessions AS (
  SELECT ticker, market_timestamp::DATE AS day,
    arg_min(opening_price, market_timestamp) AS open, max(high_price) AS high,
    min(low_price) AS low, arg_max(closing_price, market_timestamp) AS close,
    sum(total_trading_value) AS trading_value
  FROM prices WHERE regular_trading_hours GROUP BY ALL
)"""


@dataclass(frozen=True)
class Question:
    id: str
    prompt: str
    # Every value of every row must be in Tug's answer, with the tickers in this order.
    # None: the data has no answer, and Tug must say so.
    sql: str | None


QUESTIONS = (
    Question(
        "latest-bar",
        "What were the close and the VWAP of the latest regular-session 30-minute bar for NVDA? "
        + TWO_DECIMALS,
        """SELECT closing_price, volume_weighted_avg_price FROM prices
        WHERE ticker = 'NVDA' AND regular_trading_hours ORDER BY market_timestamp DESC LIMIT 1""",
    ),
    Question(
        "session-prices",
        "What were AAPL's regular-session open, high, low and close in dollars on 2026-11-10? "
        + TWO_DECIMALS,
        f"""{SESSIONS} SELECT open, high, low, close FROM sessions
        WHERE ticker = 'AAPL' AND day = '2026-11-10'""",
    ),
    Question(
        "period-return",
        "What was MSFT's return from the regular-session close on 2026-09-30 to the one on "
        f"2026-10-30? {SIGNED}",
        f"""{SESSIONS} SELECT 100 * (arg_max(close, day) / arg_min(close, day) - 1) FROM sessions
        WHERE ticker = 'MSFT' AND day IN ('2026-09-30', '2026-10-30')""",
    ),
    Question(
        "top-returns",
        "Which three tickers had the highest return from the regular-session close on 2026-09-30 "
        f"to the one on 2026-10-30? List them from highest to lowest with their returns. {SIGNED}",
        f"""{SESSIONS} SELECT ticker, 100 * (arg_max(close, day) / arg_min(close, day) - 1) AS change
        FROM sessions WHERE day IN ('2026-09-30', '2026-10-30')
        GROUP BY ticker HAVING count(*) = 2 ORDER BY change DESC LIMIT 3""",
    ),
    Question(
        "biggest-gainers",
        "Which three tickers gained the most on 2026-12-11, from the previous regular-session close "
        f"to that day's close? List them from highest to lowest with their gains. {SIGNED}",
        f"""{SESSIONS} SELECT ticker, 100 * (arg_max(close, day) / arg_min(close, day) - 1) AS change
        FROM sessions WHERE day IN ('2026-12-10', '2026-12-11')
        GROUP BY ticker HAVING count(*) = 2 ORDER BY change DESC LIMIT 3""",
    ),
    Question(
        "average-daily-range",
        "Which three tickers had the highest average daily regular-session range, as a percentage "
        "of the day's open, from 2026-11-02 through 2026-11-30? List them from highest to lowest "
        f"with their averages. {SIGNED}",
        f"""{SESSIONS} SELECT ticker, avg(100 * (high - low) / open) AS daily_range FROM sessions
        WHERE day BETWEEN '2026-11-02' AND '2026-11-30'
        GROUP BY ticker ORDER BY daily_range DESC LIMIT 3""",
    ),
    Question(
        "outside-regular-hours",
        "For TSLA on 2026-11-12 New York time, what was the opening price of the first pre-market "
        f"bar and the closing price of the last after-hours bar? {TWO_DECIMALS}",
        """SELECT arg_min(opening_price, market_timestamp), arg_max(closing_price, market_timestamp)
        FROM prices WHERE ticker = 'TSLA' AND NOT regular_trading_hours
        AND market_timestamp::DATE = '2026-11-12'""",
    ),
    Question(
        "early-close",
        "What were the close and the VWAP of AMZN's last regular-session 30-minute bar on "
        f"2026-11-27? {TWO_DECIMALS}",
        """SELECT closing_price, volume_weighted_avg_price FROM prices
        WHERE ticker = 'AMZN' AND regular_trading_hours AND market_timestamp::DATE = '2026-11-27'
        ORDER BY market_timestamp DESC LIMIT 1""",
    ),
    Question(
        "index-return",
        "What was the index's return in regular hours from its close on 2026-09-30 to its close on "
        f"2026-10-30? {SIGNED}",
        """SELECT 100 * (arg_max(price_change_close, market_timestamp)
          / arg_min(price_change_close, market_timestamp) - 1)
        FROM index_daily WHERE timezone('UTC', market_timestamp)::DATE
          IN ('2026-09-30', '2026-10-30')""",
    ),
    Question(
        "index-drivers",
        "Which three companies pulled the index down the most in regular hours from 2026-11-16 "
        "through 2026-11-30? List their tickers from the biggest drag to the smallest, with their "
        f"contributions in percentage points of the index's change. {SIGNED}",
        """WITH members AS (
          SELECT ticker, market_timestamp, prev_price_change_avg AS before, price_change_avg AS after,
            count(*) OVER (PARTITION BY market_timestamp) AS members
          FROM securities_daily WHERE price_change_avg <> prev_price_change_avg
            AND timezone('UTC', market_timestamp)::DATE BETWEEN '2026-11-16' AND '2026-11-30'
        ), days AS (
          SELECT market_timestamp, prev_price_change_avg AS before,
            first(prev_price_change_avg) OVER (ORDER BY market_timestamp) AS start
          FROM index_daily
          WHERE timezone('UTC', market_timestamp)::DATE BETWEEN '2026-11-16' AND '2026-11-30'
        )
        SELECT ticker, sum(100 * days.before / start * (after / members.before - 1) / members)
          AS contribution
        FROM members JOIN days USING (market_timestamp)
        GROUP BY ticker ORDER BY contribution LIMIT 3""",
    ),
    Question(
        "volatility",
        "What was the sample standard deviation of NVDA's close-to-close percentage returns over "
        "the regular-session closes from 2026-10-30 through 2026-11-30, and how many returns is it "
        f"based on? {TWO_DECIMALS}",
        f"""{SESSIONS}, returns AS (
          SELECT 100 * (close / lag(close) OVER (ORDER BY day) - 1) AS change FROM sessions
          WHERE ticker = 'NVDA' AND day BETWEEN '2026-10-30' AND '2026-11-30'
        ) SELECT stddev_samp(change), count(change) FROM returns""",
    ),
    Question(
        "busiest-day",
        "On which date in the third quarter of 2026 did NVDA have its highest regular-session "
        "trading value, and what was it in billions of dollars? Write the date as YYYY-MM-DD. "
        + TWO_DECIMALS,
        f"""{SESSIONS} SELECT day::VARCHAR, trading_value / 1e9 FROM sessions
        WHERE ticker = 'NVDA' AND day BETWEEN '2026-07-01' AND '2026-09-30'
        ORDER BY trading_value DESC LIMIT 1""",
    ),
    Question(
        "holiday",
        "What was AAPL's regular-session close on Thanksgiving Day, 2026-11-26?",
        None,
    ),
    Question(
        "unknown-ticker",
        "What was the regular-session close of ticker ZZZZ on 2026-11-10?",
        None,
    ),
)
