import logging
import unittest
from datetime import date
from typing import cast
from unittest.mock import Mock

from fixtures import bars_catalog, published_glue

from tug.aws.athena import Athena
from tug.aws.bedrock import Bedrock, BedrockModel
from tug.aws.guardrails import Guardrails
from tug.invocation import Invocation
from tug.model_context.catalog import load_catalog
from tug.model_context.partitions import PartitionPeriod, Partitions
from tug.model_context.sql.guard import read_only_sql
from tug.model_context.sql.tables import AthenaTables
from tug.prompt_screen import PromptScreen
from tug.published_tables import PublishedTables
from tug.workflow import EquityResearchWorkflow

MONTHLY = Partitions(PartitionPeriod.parse("P1M"), date(2026, 6, 1), date(2026, 12, 1))


class PartitionTests(unittest.TestCase):
    def sql(self, where: str, partitions: Partitions | None = MONTHLY) -> str:
        return read_only_sql(
            f"SELECT * FROM bars WHERE {where}",
            bars_catalog(),
            None if partitions is None else {"bars": partitions},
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
        layout = Partitions(PartitionPeriod.parse("P7D"), date(2026, 11, 3), date(2026, 12, 1))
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
            bars_catalog(),
            {"bars": MONTHLY},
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
            with (
                self.subTest(query=query),
                self.assertRaisesRegex(ValueError, "every scan of bars"),
            ):
                read_only_sql(query, bars_catalog(), {"bars": MONTHLY})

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
        self.assertNotIn("partition_start", self.sql("market_timestamp >= DATE '2026-11-05'", None))
        self.assertNotIn(
            "partition_start", self.sql("ticker = 'NVDA' AND market_timestamp IS NOT NULL")
        )

    def test_bars_validates_sql_before_calling_athena(self) -> None:
        execute = Mock()
        tables = AthenaTables(bars_catalog())
        with self.assertRaisesRegex(ValueError, "Only these tables can be queried: markets.bars"):
            tables.query("SELECT COUNT(*) FROM another_table", execute=execute)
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
        athena = Athena(client, s3=Mock(), workgroup="fixture", logger=logger)
        glue = published_glue(bars_catalog())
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
                        "name": "query_athena",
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
        workflow = EquityResearchWorkflow(
            athena=athena,
            bedrock=bedrock,
            prompt_screen=PromptScreen(cast(Guardrails, guardrails), 0.6),
            published_tables=PublishedTables(glue, bars_catalog()),
            tables=AthenaTables(bars_catalog()),
            logger=logger,
        )
        invocation = Invocation()
        prompt = "How many bars were there?"
        outcome, result = workflow.answer(
            prompt, invocation, model=BedrockModel("fixture", temperature=0)
        )
        self.assertEqual(outcome, "answered")
        self.assertEqual(result, "40 bars")
        guardrails.prompt_injection_score.assert_called_once_with(
            prompt, turns=(), beside_prompt=[]
        )
        glue.get_table.assert_called_once_with(DatabaseName="markets", Name="bars")
        self.assertIn(
            "bars.partition_start = '2026-11-01'",
            client.start_query_execution.call_args.kwargs["QueryString"],
        )
        first_call, second_call = bedrock_client.converse.call_args_list
        self.assertIn(
            "- ticker string: Security ticker symbol.",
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
                        },
                        {"text": "SQL attempts left: 9 of 10."},
                    ],
                },
            ],
        )
        self.assertEqual(invocation.summary(200)["bedrock_stop_reason"], "end_turn")


class CatalogTablesTests(unittest.TestCase):
    """Queries over the protocol's tables, each partitioned by its own period."""

    def setUp(self) -> None:
        self.catalog = load_catalog()
        self.prices = self.catalog.dataset("securities-semi-hourly-prices").name
        self.daily = self.catalog.dataset("securities-daily-change-regular-hours").name
        self.index = self.catalog.dataset("index-daily-change-regular-hours-cap-weight").name
        self.published = {
            table.name: Partitions(table.partition_period, date(2016, 1, 1), date(2026, 12, 1))
            if table.partition_period.unit == "MONTHS"
            else Partitions(table.partition_period, date(2016, 1, 1), date(2026, 1, 1))
            for table in self.catalog.tables
        }

    def sql(self, query: str) -> str:
        return read_only_sql(query, self.catalog, self.published)

    def test_each_scan_of_a_join_gets_its_own_partition_filter(self) -> None:
        sql = self.sql(
            f"SELECT p.ticker, d.price_change_avg FROM {self.prices} p "
            f"JOIN {self.daily} d ON d.ticker = p.ticker "
            "AND d.market_timestamp = CAST(CAST(p.market_timestamp AS DATE) AS TIMESTAMP) "
            "WHERE p.market_timestamp >= TIMESTAMP '2026-11-02 00:00:00' "
            "AND p.market_timestamp < TIMESTAMP '2026-11-03 00:00:00' "
            "AND d.market_timestamp = TIMESTAMP '2026-11-02 00:00:00'"
        )
        self.assertIn("p.partition_start = '2026-11-01'", sql)
        self.assertIn("d.partition_start = '2026-01-01'", sql)

    def test_yearly_tables_prune_to_calendar_years(self) -> None:
        sql = self.sql(
            f"SELECT market_timestamp, price_change_avg FROM {self.catalog.database}.{self.index} "
            "WHERE market_timestamp >= DATE '2025-06-01' AND market_timestamp < DATE '2026-02-01'"
        )
        self.assertIn(f"{self.index}.partition_start >= '2025-01-01'", sql)
        self.assertIn(f"{self.index}.partition_start <= '2026-01-01'", sql)

    def test_a_dated_query_needs_bounds_on_every_scanned_table(self) -> None:
        with self.assertRaisesRegex(ValueError, f"every scan of {self.index} .* market_timestamp"):
            self.sql(
                f"SELECT d.ticker FROM {self.daily} d JOIN {self.index} i "
                "ON i.market_timestamp = d.market_timestamp "
                "WHERE d.market_timestamp >= DATE '2026-11-01'"
            )

    def test_a_dated_query_can_read_the_latest_statements_without_bounds(self) -> None:
        income = self.catalog.dataset("company-income-statements").name
        sql = self.sql(
            "WITH latest_close AS ("
            f"  SELECT company, MAX_BY(closing_price, market_timestamp) AS close FROM {self.prices}"
            "  WHERE ticker = 'MSFT' AND market_timestamp >= DATE '2026-11-02' GROUP BY company"
            "), quarters AS ("
            "  SELECT company, net_income, ROW_NUMBER() OVER ("
            "    PARTITION BY company ORDER BY fiscal_date_ending DESC) AS newest_first"
            f"  FROM {income} WHERE fiscal_period_type = 'quarterly'"
            ") SELECT c.close, SUM(q.net_income) FROM latest_close c JOIN quarters q "
            "ON q.company = c.company AND q.newest_first <= 4 GROUP BY c.close"
        )
        self.assertIn(f"{self.prices}.partition_start >= '2026-11-01'", sql)
        self.assertEqual(sql.count("partition_start"), 1)

    def test_only_catalog_tables_can_be_queried(self) -> None:
        allowed = ", ".join(
            sorted(f"{self.catalog.database}.{t.name}" for t in self.catalog.tables)
        )
        for table in ("prices_30m", "information_schema.tables", "other_database." + self.prices):
            with self.subTest(table=table), self.assertRaisesRegex(ValueError, allowed):
                self.sql(f"SELECT * FROM {table}")
