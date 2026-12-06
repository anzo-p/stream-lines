import re

from .query import CATALOG, MAX_ROWS, read_only_sql


MAX_RESULT_BYTES = 24_000


class Bars:
    def __init__(self, athena, *, database, table):
        self.athena = athena
        self.database = database
        self.table = table

    def latest_regular_bar_vwap(self, ticker, latest_partition, deadline, invocation):
        if not isinstance(ticker, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.-]{0,14}", ticker
        ):
            raise ValueError("Provide one ticker symbol, such as NVDA.")
        ticker = ticker.upper()
        base = (
            "SELECT market_timestamp, MIN(volume_weighted_avg_price) AS vwap, "
            "MAX(volume_weighted_avg_price) AS max_vwap "
            f"FROM {self.database}.{self.table} "
            f"WHERE ticker = '{ticker}' AND regular_trading_hours = true"
        )
        newest = " GROUP BY market_timestamp ORDER BY market_timestamp DESC LIMIT 1"
        if latest_partition is not None:
            result = self.query_bars(
                f"{base} AND partition_start = '{latest_partition.isoformat()}'{newest}",
                deadline,
                invocation,
            )
            if result.get("rows") or "error" in result:
                return ticker, result
        return ticker, self.query_bars(base + newest, deadline, invocation)

    def query_bars(self, sql, deadline, invocation, *, partitions=None):
        validated_sql = read_only_sql(sql, self.database, self.table, partitions=partitions)
        return self.athena.execute(
            validated_sql,
            deadline,
            invocation,
            database=self.database,
            catalog=CATALOG,
            max_rows=MAX_ROWS,
            max_result_bytes=MAX_RESULT_BYTES,
        )
