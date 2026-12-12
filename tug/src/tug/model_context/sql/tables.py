"""Run queries over the catalog tables through a supplied SQL executor."""

from collections.abc import Callable, Mapping
from typing import Any

from ..catalog import Catalog
from ..partitions import Partitions
from .guard import MAX_ROWS, read_only_sql
from .latest_vwap import SEMI_HOURLY_PRICES, latest_regular_bar_vwap_sql

MAX_RESULT_BYTES = 24_000


class AthenaTables:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def query(
        self,
        sql: object,
        *,
        execute: Callable[..., dict[str, Any]],
        published: Mapping[str, Partitions] | None = None,
    ) -> dict[str, Any]:
        validated_sql = read_only_sql(sql, self.catalog, published)
        return execute(
            validated_sql,
            database=self.catalog.database,
            catalog=self.catalog.catalog,
            max_rows=MAX_ROWS,
            max_result_bytes=MAX_RESULT_BYTES,
        )

    def latest_regular_bar_vwap(
        self,
        ticker: object,
        published: Mapping[str, Partitions],
        *,
        execute: Callable[..., dict[str, Any]],
    ) -> dict[str, Any]:
        latest_partition = published[self.catalog.dataset(SEMI_HOURLY_PRICES).name].latest
        ticker, sql = latest_regular_bar_vwap_sql(self.catalog, ticker, partition=latest_partition)
        result = self.query(sql, execute=execute)
        if not result.get("rows") and "error" not in result:
            ticker, sql = latest_regular_bar_vwap_sql(self.catalog, ticker)
            result = self.query(sql, execute=execute)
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
