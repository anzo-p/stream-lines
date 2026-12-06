import logging
import unittest
from datetime import date
from time import monotonic
from unittest.mock import Mock

from tug.athena import AthenaBars, read_only_sql
from tug.invocation import Invocation
from tug.market_data import MarketData
from tug.partitions import BarPartitions


MONTHLY = BarPartitions(date(2026, 6, 1), date(2026, 12, 1))


def published_table(unit, interval, date_range):
    return {
        "PartitionKeys": [{"Name": "partition_start", "Type": "string"}],
        "Parameters": {
            "projection.enabled": "true",
            "projection.partition_start.type": "date",
            "projection.partition_start.format": "yyyy-MM-dd",
            "projection.partition_start.range": date_range,
            "projection.partition_start.interval.unit": unit,
            "projection.partition_start.interval": str(interval),
        },
        "StorageDescriptor": {"Columns": [{"Name": "market_timestamp", "Type": "timestamp"}]},
    }


class PartitionTests(unittest.TestCase):
    def sql(self, where, partitions=MONTHLY):
        return read_only_sql(f"SELECT * FROM bars WHERE {where}", "markets", "bars", partitions=partitions)

    def test_monthly_bounds_keep_exact_timestamp_filter_and_exclude_midnight_partition(self):
        sql = self.sql(
            "market_timestamp >= TIMESTAMP '2026-11-16 12:00:00' "
            "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00'"
        )
        self.assertIn("bars.partition_start = '2026-11-01'", sql)
        self.assertIn("market_timestamp >= CAST('2026-11-16 12:00:00' AS TIMESTAMP)", sql)
        self.assertIn("market_timestamp < CAST('2026-12-01 00:00:00' AS TIMESTAMP)", sql)

    def test_exclusive_upper_bound_after_midnight_includes_that_partition(self):
        sql = self.sql(
            "DATE '2026-11-16' <= market_timestamp "
            "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00.001'"
        )
        self.assertIn("bars.partition_start >= '2026-11-01'", sql)
        self.assertIn("bars.partition_start <= '2026-12-01'", sql)

    def test_fixed_day_partitions_use_the_published_anchor(self):
        table = published_table("DAYS", 7, "2026-11-03,2026-12-01")
        layout = BarPartitions.from_table(table)
        sql = self.sql("CAST(market_timestamp AS DATE) BETWEEN DATE '2026-11-08' AND DATE '2026-11-11'", layout)
        self.assertIn("bars.partition_start >= '2026-11-03'", sql)
        self.assertIn("bars.partition_start <= '2026-11-10'", sql)
        self.assertEqual(layout.latest, date(2026, 12, 1))

    def test_ctes_and_self_join_prune_each_physical_scan(self):
        sql = read_only_sql(
            "WITH earlier AS (SELECT * FROM bars a WHERE DATE(a.market_timestamp) = DATE '2026-11-05') "
            "SELECT later.* FROM bars later JOIN earlier ON later.ticker = earlier.ticker "
            "WHERE later.market_timestamp >= TIMESTAMP '2026-12-01 00:00:00'",
            "markets", "bars", partitions=MONTHLY,
        )
        self.assertIn("a.partition_start = '2026-11-01'", sql)
        self.assertIn("later.partition_start >= '2026-12-01'", sql)

    def test_or_can_prune_when_both_branches_are_dated(self):
        sql = self.sql("DATE(market_timestamp) = DATE '2026-11-05' OR DATE(market_timestamp) = DATE '2026-12-02'")
        self.assertIn("bars.partition_start >= '2026-11-01'", sql)
        self.assertIn("bars.partition_start <= '2026-12-01'", sql)
        sql = self.sql("DATE(market_timestamp) = DATE '2026-11-05' OR ticker = 'NVDA'")
        self.assertNotIn("partition_start", sql)

    def test_ambiguous_dates_require_explicit_bounds_on_each_scan(self):
        queries = [
            "SELECT * FROM bars WHERE market_timestamp >= CURRENT_DATE - INTERVAL '7' DAY",
            "WITH b AS (SELECT market_timestamp AS ts FROM bars) SELECT * FROM b WHERE ts >= DATE '2026-11-05'",
            "SELECT a.* FROM bars a JOIN bars b ON a.ticker = b.ticker WHERE DATE(a.market_timestamp) = DATE '2026-11-05'",
            "SELECT a.* FROM bars a LEFT JOIN bars b ON a.ticker = b.ticker AND b.market_timestamp >= DATE '2026-11-05'",
            "SELECT count(*) FILTER (WHERE market_timestamp >= DATE '2026-11-05') FROM bars",
        ]
        for query in queries:
            with self.subTest(query=query), self.assertRaisesRegex(ValueError, "every bars scan"):
                read_only_sql(query, "markets", "bars", partitions=MONTHLY)

    def test_explicit_bounds_allow_relative_dates_and_are_not_duplicated(self):
        sql = self.sql("market_timestamp >= CURRENT_DATE - INTERVAL '7' DAY AND partition_start >= '2026-11-01'")
        self.assertEqual(sql.count("partition_start"), 1)

    def test_partition_filter_must_cover_the_timestamp_range(self):
        windows = (
            "partition_start >= '2026-11-16'",
            "partition_start > '2026-11-01'",
            "partition_start < '2026-11-01'",
        )
        for window in windows:
            with self.subTest(window=window), self.assertRaisesRegex(ValueError, "excludes a partition"):
                self.sql(
                    "market_timestamp >= TIMESTAMP '2026-11-16 00:00:00' "
                    "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00' AND " + window
                )
        sql = self.sql("DATE(market_timestamp) = DATE '2026-11-16' AND partition_start = '2026-11-01'")
        self.assertEqual(sql.count("partition_start"), 1)

    def test_unpartitioned_and_all_history_queries_stay_available(self):
        self.assertIsNone(BarPartitions.from_table({}))
        self.assertNotIn("partition_start", self.sql("market_timestamp >= DATE '2026-11-05'", None))
        self.assertNotIn("partition_start", self.sql("ticker = 'NVDA' AND market_timestamp IS NOT NULL"))

    def test_unknown_projection_requires_literal_partition_bounds(self):
        layout = BarPartitions.from_table(published_table("DAYS", 7, "2026-11-03,2026-12-02"))
        with self.assertRaisesRegex(ValueError, "every bars scan"):
            self.sql("market_timestamp >= DATE '2026-11-05'", layout)
        self.assertIn("partition_start", self.sql(
            "market_timestamp >= DATE '2026-11-05' AND partition_start >= '2026-11-03'", layout,
        ))

    def test_query_tool_sends_the_rewritten_sql_to_athena(self):
        client = Mock()
        client.start_query_execution.return_value = {"QueryExecutionId": "fixture-query"}
        client.get_query_execution.return_value = {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}
        client.get_query_results.return_value = {"ResultSet": {
            "ResultSetMetadata": {"ColumnInfo": [{"Name": "count"}]},
            "Rows": [{"Data": [{"VarCharValue": "count"}]}, {"Data": [{"VarCharValue": "40"}]}],
        }}
        logger = logging.getLogger("test-tug")
        bars = AthenaBars(client, database="markets", table="bars", workgroup="fixture", logger=logger)
        glue = Mock()
        glue.get_table.return_value = {"Table": published_table("MONTHS", 1, "2026-06-01,2026-12-01")}
        bedrock = Mock()
        bedrock.converse.side_effect = [
            {"stopReason": "tool_use", "output": {"message": {"role": "assistant", "content": [{"toolUse": {
                "name": "query_bars", "toolUseId": "fixture",
                "input": {"sql": "SELECT count(*) FROM bars WHERE DATE(market_timestamp) = DATE '2026-11-05'"},
            }}]}}},
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars"}]}}},
        ]
        agent = MarketData(glue=glue, bedrock=bedrock, bars=bars, model_id="fixture", logger=logger)
        outcome, result = agent.answer("How many bars were there?", monotonic() + 10, Invocation())
        self.assertEqual(outcome, "answered")
        self.assertEqual(result["query_ids"], ["fixture-query"])
        self.assertIn(
            "bars.partition_start = '2026-11-01'", client.start_query_execution.call_args.kwargs["QueryString"],
        )
