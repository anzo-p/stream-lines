import re
import unittest
from dataclasses import replace
from datetime import date

from fixtures import bars_catalog
from sqlglot import parse_one
from sqlglot.optimizer.qualify import qualify

from tug.aws.bedrock import tool_config, tool_result
from tug.model_context.catalog import Catalog, load_catalog
from tug.model_context.context import equity_research_context
from tug.model_context.guidance import Guidance
from tug.model_context.instructions import INDICATOR_CHOICE
from tug.model_context.partitions import PartitionPeriod, Partitions
from tug.model_context.recipes import ECONOMIC, INDEX, RECIPES, example_queries
from tug.model_context.schemas import QUERY_ATHENA_OUTPUT, RUN_PYTHON_OUTPUT
from tug.model_context.sql.guard import read_only_sql
from tug.model_context.tools import (
    QUERY_ATHENA_TOOL,
    RUN_PYTHON_TOOL,
    equity_research_tools,
)

TODAY = date(2026, 12, 14)


class ModelContextTests(unittest.TestCase):
    def test_tool_definitions_and_bedrock_envelopes(self) -> None:
        tools = equity_research_tools(bars_catalog())
        self.assertEqual([tool["name"] for tool in tools], ["query_athena"])
        self.assertEqual(
            tools[0]["inputSchema"],
            {
                "type": "object",
                "properties": {"sql": {"type": "string"}},
                "required": ["sql"],
                "additionalProperties": False,
            },
        )
        self.assertIn("markets.bars", tools[0]["description"])
        self.assertEqual(
            tool_config(tools),
            {
                "tools": [
                    {
                        "toolSpec": {
                            "name": tool["name"],
                            "description": tool["description"],
                            "inputSchema": {"json": tool["inputSchema"]},
                        }
                    }
                    for tool in tools
                ]
            },
        )
        self.assertEqual(
            tool_result("query-1", {"rows": [["130"]]}),
            {
                "toolResult": {"toolUseId": "query-1", "content": [{"json": {"rows": [["130"]]}}]},
            },
        )

    def test_tools_advertise_result_schemas(self) -> None:
        tools = equity_research_tools(bars_catalog(), python_enabled=True)
        output_schemas = {
            tool["name"]: tool["outputSchema"] for tool in tools if "outputSchema" in tool
        }
        self.assertEqual(
            output_schemas,
            {
                QUERY_ATHENA_TOOL: QUERY_ATHENA_OUTPUT,
                RUN_PYTHON_TOOL: RUN_PYTHON_OUTPUT,
            },
        )
        for tool in tool_config(tools)["tools"]:
            self.assertNotIn("outputSchema", tool["toolSpec"])

    def context(self, catalog: Catalog, guidance: Guidance = Guidance.GUIDED) -> str:
        published = {
            table.name: Partitions(table.partition_period, date(2016, 1, 1), date(2026, 1, 1))
            for table in catalog.tables
        }
        return equity_research_context(
            catalog,
            published,
            tools=equity_research_tools(catalog),
            max_rows=75,
            max_chars=6_000,
            max_query_attempts=8,
            today=TODAY,
            guidance=guidance,
        )

    def test_system_context_describes_every_table_from_the_protocol(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog)
        measures = context.split("# Calculated measures\n")[1].split("# Writing SQL")[0]
        self.assertIn("- price_to_book (P/B, market to book) = market_value / book_value", measures)
        for table in catalog.tables:
            section = context.split(f"## {catalog.database}.{table.name}\n")[1].split("\n\n")[0]
            self.assertIn(f"Key: {', '.join(table.key)}.", section)
            self.assertIn("The oldest starts on 2016-01-01, the newest on 2026-01-01.", section)
            self.assertIn(table.partition_description, section)
            for source in table.derived_from:
                self.assertIn(f"Built from {catalog.database}.{source.source}, joined on", section)
            for column in table.columns:
                self.assertIn(f"- {column.name} {column.glue_type}: ", context)
        self.assertIn("13 per full session", context)
        self.assertIn("so prices of the same security can be compared directly", context)
        self.assertIn("one partition per calendar month.", context)
        self.assertIn("one partition per calendar year.", context)
        self.assertIn("Today's UTC date is 2026-12-14.", context)
        self.assertIn("at most 75 rows and 6,000 characters per query", context)
        self.assertIn("up to 8 SQL attempts", context)

    def test_tables_with_the_session_in_progress_say_what_its_rows_hold(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog)
        for table in catalog.tables:
            section = context.split(f"## {catalog.database}.{table.name}\n")[1].split("\n\n")[0]
            said_here_or_earlier = "\nIn progress: " in section or re.search(
                r"\nThe same as in \S+: [^\n]*in progress", section
            )
            with self.subTest(table.name):
                self.assertEqual(
                    bool(said_here_or_earlier), table.session_in_progress_semantics is not None
                )
        self.assertIn("In progress: Rows of the newest session date can hold the session", context)
        self.assertIn("price_change_close is as of the latest trades", context)
        self.assertIn("In progress: Each security's newest window can be in progress", context)
        self.assertIn("closing_price is as of its latest trade", context)

    def test_the_tables_are_listed_in_brief_before_their_sections(self) -> None:
        catalog = load_catalog()
        tables = self.context(catalog).split("# Tables\n\n")[1].split("\n\n## ")[0]
        self.assertEqual(
            [line.split(":")[0] for line in tables.splitlines()],
            [f"- {catalog.database}.{table.name}" for table in catalog.tables],
        )
        self.assertIn(
            "- stream_lines_equity_research.economic_series_daily: "
            "One row per FRED series and date.\n",
            tables + "\n",
        )

    def test_a_text_that_an_earlier_table_has_is_said_once(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog)
        sessions = catalog.table("securities_daily_change_regular_hours").session_semantics
        assert sessions is not None
        self.assertEqual(context.count(sessions[:60]), 1)
        equal_weight = context.split(
            f"## {catalog.database}.index_daily_change_regular_hours_equal_weight\n"
        )[1].split("\n\n")[0]
        self.assertIn(
            f"The same as in {catalog.database}.securities_daily_change_regular_hours: "
            "market_timestamp, sessions, in progress and regular trading hours.",
            equal_weight,
        )
        self.assertIn(
            f"The same as in {catalog.database}.index_daily_change_regular_hours_cap_weight: "
            "coverage.",
            equal_weight,
        )
        self.assertNotIn("\nCoverage: ", equal_weight)

    def test_partitions_are_explained_once_in_the_sql_rules(self) -> None:
        context = self.context(load_catalog())
        sql = context.split("# Writing SQL\n")[1].split("\n# ")[0]
        self.assertIn("the newest partition is still open", sql)
        self.assertEqual(context.count("partition is still open"), 1)

    def test_the_index_members_are_todays_companies_followed_back(self) -> None:
        context = self.context(load_catalog())
        self.assertIn("about 200 of today's largest S&P 500 companies, followed back", context)
        self.assertIn("companies that shrank or left the S&P 500 are missing", context)

    def test_the_latest_economic_reading_can_be_newer_than_the_newest_session(self) -> None:
        catalog = load_catalog()
        section = self.context(catalog).split(f"## {catalog.database}.economic_series_daily\n")[1]
        section = section.split("\n\n")[0]
        self.assertIn("use each series' latest earlier value.", section)
        self.assertIn("use its newest row, even when it is dated after the newest session", section)

    def test_statements_are_dated_by_fiscal_period_and_have_no_sessions(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog)
        section = context.split(f"## {catalog.database}.company_income_statements\n")[1]
        section = section.split("\n## ")[0]
        self.assertNotIn("Sessions:", section)
        self.assertIn("filter by fiscal_period_type", section)
        self.assertIn("bounds on the table's fiscal_date_ending or market_timestamp", context)
        self.assertIn("Name the fiscal period of every amount", context)
        self.assertIn("needs both: join them on company", context)

    def test_daily_rows_join_30_minute_bars_by_new_york_date(self) -> None:
        self.assertIn(
            "joined on securities_daily_change_regular_hours.ticker = "
            "securities_semi_hourly_prices.ticker "
            "AND CAST(securities_daily_change_regular_hours.market_timestamp AS DATE) = "
            "CAST(at_timezone(with_timezone(securities_semi_hourly_prices.market_timestamp, 'UTC'), "
            "'America/New_York') AS DATE).",
            self.context(load_catalog()),
        )

    def test_system_context_uses_column_names_instead_of_protocol_properties(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog)
        for table in catalog.tables:
            for column in table.columns:
                if column.property != column.name:
                    self.assertNotRegex(context, rf"\b{column.property}\b")
        self.assertIn("that field / prev_price_change_close", context)

    def test_tables_that_share_a_schema_describe_their_columns_once(self) -> None:
        context = self.context(load_catalog())
        self.assertEqual(context.count("- price_change_avg double:"), 1)
        self.assertIn("Meaning and columns: the same as", context)

    def test_example_queries_pass_the_sql_guard_and_use_existing_columns(self) -> None:
        catalog = load_catalog()
        published = {
            table.name: Partitions(table.partition_period, date(2016, 1, 1), date(2026, 1, 1))
            for table in catalog.tables
        }
        schema = {
            catalog.database: {
                table.name: {column.name: column.glue_type for column in table.columns}
                for table in catalog.tables
            }
        }
        examples = list(example_queries(catalog, TODAY))
        self.assertEqual(len(examples), len(RECIPES))
        for question, sql in examples:
            with self.subTest(question):
                self.assertIn(sql, self.context(catalog))
                self.assertIn("partition_start", read_only_sql(sql, catalog, published))
                qualify(
                    parse_one(sql, read="trino"),
                    schema=schema,
                    dialect="trino",
                    validate_qualify_columns=True,
                )

    def test_the_economic_example_pivots_every_series_the_schema_lists(self) -> None:
        catalog = load_catalog()
        series_ids = next(
            column.allowed_values
            for column in catalog.dataset(ECONOMIC).columns
            if column.name == "series_id"
        )
        sql = next(sql for _, sql in example_queries(catalog, TODAY) if "series_id" in sql)
        self.assertGreaterEqual(len(series_ids), 7)
        for series_id in series_ids:
            with self.subTest(series_id):
                self.assertIn(f"WHEN series_id = '{series_id}' THEN value END", sql)
                self.assertIn(f"s.{series_id.lower()}", sql)

    def test_guided_answers_see_the_measures_notes_and_indicator_examples(self) -> None:
        context = self.context(load_catalog(), Guidance.GUIDED)
        self.assertIn(INDICATOR_CHOICE[Guidance.GUIDED], context)
        self.assertNotIn(INDICATOR_CHOICE[Guidance.EXPLORATORY], context)
        self.assertIn("\n- price_to_book (P/B, market to book) = ", context)
        notes = context.split("# Market indicators\n")[1].split("\n# ")[0]
        for name in ("breadth", "realized_volatility", "vix_term_structure"):
            self.assertIn(f"\n- {name}", notes)
        self.assertIn("\n  Calculation: VIXCLS divided by VXVCLS", notes)
        self.assertEqual(context.count("```sql"), len(RECIPES))

    def test_exploratory_answers_choose_the_indicators_themselves(self) -> None:
        catalog = load_catalog()
        context = self.context(catalog, Guidance.EXPLORATORY)
        self.assertIn(INDICATOR_CHOICE[Guidance.EXPLORATORY], context)
        self.assertNotIn(INDICATOR_CHOICE[Guidance.GUIDED], context)
        self.assertNotIn("# Market indicators", context)
        measures = context.split("# Calculated measures\n")[1].split("\n# ")[0]
        assert catalog.calculated_measures is not None
        self.assertIn(catalog.calculated_measures.description, measures)
        self.assertEqual(
            re.findall(r"^- (\w+)", measures, re.MULTILINE),
            [m.name for m in catalog.calculated_measures.measures if m.building_block],
        )
        guided_only = [recipe.question for recipe in RECIPES if recipe.guided_only]
        self.assertEqual(len(guided_only), 2)
        for question in guided_only:
            self.assertNotIn(question, context)
        self.assertEqual(context.count("```sql"), len(RECIPES) - len(guided_only))

    def test_both_modes_share_everything_but_the_indicators(self) -> None:
        catalog = load_catalog()
        guided, exploratory = (self.context(catalog, guidance) for guidance in Guidance)

        def between(text: str, start: str, end: str) -> str:
            return text.split(start)[1].split(end)[0]

        for start, end in (
            ("# Tables\n", "# Calculated measures"),
            ("# Writing SQL\n", "# Example queries"),
            ("# Answering\n", "\n# "),
        ):
            with self.subTest(start):
                self.assertEqual(between(guided, start, end), between(exploratory, start, end))
        self.assertEqual(
            guided.split("\n\n")[0].replace(INDICATOR_CHOICE[Guidance.GUIDED], ""),
            exploratory.split("\n\n")[0].replace(INDICATOR_CHOICE[Guidance.EXPLORATORY], ""),
        )
        for example in exploratory.split("# Example queries\n")[1].split("\n\n"):
            self.assertIn(example, guided)

    def test_example_queries_are_left_out_without_their_tables(self) -> None:
        catalog = load_catalog()
        only_index = replace(catalog, tables=(catalog.dataset(INDEX),))
        self.assertEqual(list(example_queries(only_index, TODAY)), [])
        self.assertNotIn("# Example queries", self.context(only_index))

    def test_python_guidance_follows_the_advertised_tools(self) -> None:
        for python_enabled in (False, True):
            with self.subTest(python_enabled=python_enabled):
                tools = equity_research_tools(bars_catalog(), python_enabled=python_enabled)
                context = equity_research_context(
                    bars_catalog(),
                    {
                        "bars": Partitions(
                            PartitionPeriod.parse("P1M"), date(2026, 6, 1), date(2026, 12, 1)
                        )
                    },
                    tools=tools,
                    max_rows=75,
                    max_chars=6_000,
                    max_query_attempts=8,
                    max_python_sessions=3,
                )
                if python_enabled:
                    self.assertIn(f"Use {RUN_PYTHON_TOOL}", context)
                    self.assertIn(f"You have up to 3 {RUN_PYTHON_TOOL} sessions.", context)
                else:
                    self.assertNotIn(RUN_PYTHON_TOOL, context)
