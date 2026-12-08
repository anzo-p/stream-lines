import logging
import unittest
from datetime import date
from time import monotonic
from typing import Any, cast
from unittest.mock import Mock

from tug.aws.athena import Athena
from tug.aws.bedrock import Bedrock, BedrockModel
from tug.aws.glue import partition_projection
from tug.aws.guardrails import Guardrails
from tug.invocation import Invocation
from tug.model_context.datasets.semi_hourly_bar.operations import Bars
from tug.model_context.datasets.semi_hourly_bar.partitions import BarPartitions
from tug.model_context.datasets.semi_hourly_bar.queries import read_only_sql
from tug.workflow import MarketDataWorkflow

MONTHLY = BarPartitions(date(2026, 6, 1), date(2026, 12, 1))


def published_table(unit: str, interval: int, date_range: str) -> dict[str, Any]:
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
    def sql(self, where: str, partitions: BarPartitions | None = MONTHLY) -> str:
        return read_only_sql(
            f"SELECT * FROM bars WHERE {where}", "markets", "bars", partitions=partitions
        )

    def test_monthly_bounds_keep_exact_timestamp_filter_and_exclude_midnight_partition(
        self,
    ) -> None:
        sql = self.sql(
            "market_timestamp >= TIMESTAMP '2026-11-16 12:00:00' "
            "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00'"
        )
        self.assertIn("bars.partition_start = '2026-11-01'", sql)
        self.assertIn("market_timestamp >= CAST('2026-11-16 12:00:00' AS TIMESTAMP)", sql)
        self.assertIn("market_timestamp < CAST('2026-12-01 00:00:00' AS TIMESTAMP)", sql)

    def test_exclusive_upper_bound_after_midnight_includes_that_partition(self) -> None:
        sql = self.sql(
            "DATE '2026-11-16' <= market_timestamp "
            "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00.001'"
        )
        self.assertIn("bars.partition_start >= '2026-11-01'", sql)
        self.assertIn("bars.partition_start <= '2026-12-01'", sql)

    def test_fixed_day_partitions_use_the_published_anchor(self) -> None:
        table = published_table("DAYS", 7, "2026-11-03,2026-12-01")
        layout = partition_projection(table)
        assert layout is not None
        sql = self.sql(
            "CAST(market_timestamp AS DATE) BETWEEN DATE '2026-11-08' AND DATE '2026-11-11'", layout
        )
        self.assertIn("bars.partition_start >= '2026-11-03'", sql)
        self.assertIn("bars.partition_start <= '2026-11-10'", sql)
        self.assertEqual(layout.latest, date(2026, 12, 1))

    def test_ctes_and_self_join_prune_each_physical_scan(self) -> None:
        sql = read_only_sql(
            "WITH earlier AS (SELECT * FROM bars a WHERE DATE(a.market_timestamp) = DATE '2026-11-05') "
            "SELECT later.* FROM bars later JOIN earlier ON later.ticker = earlier.ticker "
            "WHERE later.market_timestamp >= TIMESTAMP '2026-12-01 00:00:00'",
            "markets",
            "bars",
            partitions=MONTHLY,
        )
        self.assertIn("a.partition_start = '2026-11-01'", sql)
        self.assertIn("later.partition_start >= '2026-12-01'", sql)

    def test_or_can_prune_when_both_branches_are_dated(self) -> None:
        sql = self.sql(
            "DATE(market_timestamp) = DATE '2026-11-05' OR DATE(market_timestamp) = DATE '2026-12-02'"
        )
        self.assertIn("bars.partition_start >= '2026-11-01'", sql)
        self.assertIn("bars.partition_start <= '2026-12-01'", sql)
        sql = self.sql("DATE(market_timestamp) = DATE '2026-11-05' OR ticker = 'NVDA'")
        self.assertNotIn("partition_start", sql)

    def test_ambiguous_dates_require_explicit_bounds_on_each_scan(self) -> None:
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

    def test_explicit_bounds_allow_relative_dates_and_are_not_duplicated(self) -> None:
        sql = self.sql(
            "market_timestamp >= CURRENT_DATE - INTERVAL '7' DAY AND partition_start >= '2026-11-01'"
        )
        self.assertEqual(sql.count("partition_start"), 1)

    def test_partition_filter_must_cover_the_timestamp_range(self) -> None:
        windows = (
            "partition_start >= '2026-11-16'",
            "partition_start > '2026-11-01'",
            "partition_start < '2026-11-01'",
        )
        for window in windows:
            with (
                self.subTest(window=window),
                self.assertRaisesRegex(ValueError, "excludes a partition"),
            ):
                self.sql(
                    "market_timestamp >= TIMESTAMP '2026-11-16 00:00:00' "
                    "AND market_timestamp < TIMESTAMP '2026-12-01 00:00:00' AND " + window
                )
        sql = self.sql(
            "DATE(market_timestamp) = DATE '2026-11-16' AND partition_start = '2026-11-01'"
        )
        self.assertEqual(sql.count("partition_start"), 1)

    def test_unpartitioned_and_all_history_queries_stay_available(self) -> None:
        self.assertIsNone(partition_projection({}))
        self.assertNotIn("partition_start", self.sql("market_timestamp >= DATE '2026-11-05'", None))
        self.assertNotIn(
            "partition_start", self.sql("ticker = 'NVDA' AND market_timestamp IS NOT NULL")
        )

    def test_unknown_projection_requires_literal_partition_bounds(self) -> None:
        layout = partition_projection(published_table("DAYS", 7, "2026-11-03,2026-12-02"))
        with self.assertRaisesRegex(ValueError, "every bars scan"):
            self.sql("market_timestamp >= DATE '2026-11-05'", layout)
        self.assertIn(
            "partition_start",
            self.sql(
                "market_timestamp >= DATE '2026-11-05' AND partition_start >= '2026-11-03'",
                layout,
            ),
        )

    def test_bars_validates_sql_before_calling_athena(self) -> None:
        execute = Mock()
        bars = Bars(database="markets", table="bars")
        with self.assertRaisesRegex(ValueError, "Only markets.bars"):
            bars.query_bars("SELECT COUNT(*) FROM another_table", execute=execute)
        execute.assert_not_called()

    def test_query_tool_sends_the_rewritten_sql_to_athena(self) -> None:
        client = Mock()
        client.start_query_execution.return_value = {"QueryExecutionId": "fixture-query"}
        client.get_query_execution.return_value = {
            "QueryExecution": {"Status": {"State": "SUCCEEDED"}}
        }
        client.get_query_results.return_value = {
            "ResultSet": {
                "ResultSetMetadata": {"ColumnInfo": [{"Name": "count"}]},
                "Rows": [{"Data": [{"VarCharValue": "count"}]}, {"Data": [{"VarCharValue": "40"}]}],
            }
        }
        logger = logging.getLogger("test-tug")
        athena = Athena(client, workgroup="fixture", logger=logger)
        bars = Bars(database="markets", table="bars")
        glue = Mock()
        glue.get_table.return_value = {
            "Table": published_table("MONTHS", 1, "2026-06-01,2026-12-01")
        }
        bedrock_client = Mock()
        assistant_message = {
            "role": "assistant",
            "content": [
                {
                    "reasoningContent": {
                        "reasoningText": {"text": "fixture", "signature": "signed-fixture"}
                    }
                },
                {
                    "toolUse": {
                        "name": "query_bars",
                        "toolUseId": "fixture",
                        "input": {
                            "sql": "SELECT count(*) FROM bars WHERE DATE(market_timestamp) = DATE '2026-11-05'"
                        },
                    }
                },
            ],
        }
        bedrock_client.converse.side_effect = [
            {"stopReason": "tool_use", "output": {"message": assistant_message}},
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars"}]}}},
        ]
        bedrock = Bedrock(bedrock_client)
        guardrails = Mock(spec=Guardrails)
        guardrails.prompt_injection_score.return_value = 0
        workflow = MarketDataWorkflow(
            athena=athena,
            glue=glue,
            bedrock=bedrock,
            guardrails=cast(Guardrails, guardrails),
            guardrail_threshold=0.6,
            max_query_attempts=8,
            max_model_turns=10,
            bars=bars,
            logger=logger,
        )
        invocation = Invocation()
        prompt = "How many bars were there?"
        outcome, result = workflow.answer(
            prompt, monotonic() + 10, invocation, model=BedrockModel("fixture", temperature=0)
        )
        self.assertEqual(outcome, "answered")
        self.assertEqual(result, {"answer": "40 bars", "query_ids": ["fixture-query"]})
        guardrails.prompt_injection_score.assert_called_once_with(prompt)
        glue.get_table.assert_called_once_with(DatabaseName="markets", Name="bars")
        self.assertIn(
            "bars.partition_start = '2026-11-01'",
            client.start_query_execution.call_args.kwargs["QueryString"],
        )
        first_call, second_call = bedrock_client.converse.call_args_list
        self.assertIn(
            "market_timestamp timestamp, partition_start string",
            first_call.kwargs["system"][0]["text"],
        )
        self.assertEqual(first_call.kwargs["modelId"], "fixture")
        self.assertEqual(
            first_call.kwargs["inferenceConfig"], {"maxTokens": 1600, "temperature": 0}
        )
        user_message = {"role": "user", "content": [{"text": prompt}]}
        self.assertEqual(first_call.kwargs["messages"], [user_message])
        self.assertEqual(
            second_call.kwargs["messages"],
            [
                user_message,
                assistant_message,
                {
                    "role": "user",
                    "content": [
                        {
                            "toolResult": {
                                "toolUseId": "fixture",
                                "content": [
                                    {
                                        "json": {
                                            "columns": ["count"],
                                            "rows": [["40"]],
                                            "truncated": False,
                                            "query_id": "fixture-query",
                                        }
                                    }
                                ],
                            }
                        }
                    ],
                },
            ],
        )
        self.assertEqual(invocation.summary(200)["bedrock_stop_reason"], "end_turn")
