"""Run semi-hourly bar queries through a supplied SQL executor."""

from collections.abc import Callable
from datetime import date
from typing import Any

from .partitions import BarPartitions
from .queries import CATALOG, MAX_ROWS, latest_regular_bar_vwap_sql, read_only_sql

MAX_RESULT_BYTES = 24_000


class Bars:
    def __init__(self, *, database: str, table: str) -> None:
        self.database = database
        self.table = table

    def latest_regular_bar_vwap(
        self,
        ticker: object,
        latest_partition: date | None,
        *,
        execute: Callable[..., dict[str, Any]],
    ) -> dict[str, Any]:
        ticker, sql = latest_regular_bar_vwap_sql(
            self.database, self.table, ticker, partition=latest_partition
        )
        result = self.query_bars(sql, execute=execute)
        if latest_partition is not None and not result.get("rows") and "error" not in result:
            ticker, sql = latest_regular_bar_vwap_sql(self.database, self.table, ticker)
            result = self.query_bars(sql, execute=execute)
        if "error" in result:
            return result

        finding: dict[str, Any] = {
            "ticker": ticker,
            "query_id": result["query_id"],
            "status": "no_bar",
            "bar_start_utc": None,
            "vwap": None,
        }
        if result["rows"]:
            timestamp, vwap, highest = result["rows"][0]
            finding["bar_start_utc"] = timestamp
            if vwap is None:
                finding["status"] = "missing_vwap"
            elif vwap != highest:
                finding["status"] = "conflicting_vwap"
            else:
                finding.update(status="found", vwap=vwap)
        return finding

    def query_bars(
        self,
        sql: object,
        *,
        execute: Callable[..., dict[str, Any]],
        partitions: BarPartitions | None = None,
    ) -> dict[str, Any]:
        validated_sql = read_only_sql(sql, self.database, self.table, partitions=partitions)
        return execute(
            validated_sql,
            database=self.database,
            catalog=CATALOG,
            max_rows=MAX_ROWS,
            max_result_bytes=MAX_RESULT_BYTES,
        )
