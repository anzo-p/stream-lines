import unittest
from datetime import date

from fixtures import bars_catalog

from tug.aws.bedrock import tool_config, tool_result
from tug.model_context.catalog import load_catalog
from tug.model_context.context import market_data_context
from tug.model_context.partitions import PartitionPeriod, Partitions
from tug.model_context.schemas import LATEST_VWAP_OUTPUT, QUERY_ATHENA_OUTPUT, RUN_PYTHON_OUTPUT
from tug.model_context.tools import (
    LATEST_VWAP_TOOL,
    QUERY_ATHENA_TOOL,
    RUN_PYTHON_TOOL,
    market_data_tools,
)


class ModelContextTests(unittest.TestCase):
    def test_tool_definitions_and_bedrock_envelopes(self) -> None:
        tools = market_data_tools(bars_catalog())
        self.assertEqual(len(tools), 2)
        for tool, name, argument in zip(
            tools, ("query_athena", "latest_regular_bar_vwap"), ("sql", "ticker")
        ):
            self.assertEqual(tool["name"], name)
            self.assertEqual(
                tool["inputSchema"],
                {
                    "type": "object",
                    "properties": {argument: {"type": "string"}},
                    "required": [argument],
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
        tools = market_data_tools(bars_catalog(), python_enabled=True)
        output_schemas = {
            tool["name"]: tool["outputSchema"] for tool in tools if "outputSchema" in tool
        }
        self.assertEqual(
            output_schemas,
            {
                QUERY_ATHENA_TOOL: QUERY_ATHENA_OUTPUT,
                LATEST_VWAP_TOOL: LATEST_VWAP_OUTPUT,
                RUN_PYTHON_TOOL: RUN_PYTHON_OUTPUT,
            },
        )
        for tool in tool_config(tools)["tools"]:
            self.assertNotIn("outputSchema", tool["toolSpec"])

    def test_system_context_describes_every_table_and_its_partitions(self) -> None:
        catalog = load_catalog()
        published = {
            table.name: Partitions(table.partition_period, date(2016, 1, 1), date(2026, 1, 1))
            for table in catalog.tables
        }
        context = market_data_context(
            catalog,
            published,
            tools=market_data_tools(catalog),
            max_rows=75,
            max_query_attempts=8,
            today=date(2026, 12, 6),
        )
        for table in catalog.tables:
            self.assertIn(
                f"{catalog.database}.{table.name}, with columns market_timestamp timestamp", context
            )
        self.assertIn(
            "ticker string, company string, regular_trading_hours boolean, opening_price double",
            context,
        )
        self.assertIn("total_trading_value double, partition_start string.", context)
        self.assertIn("2016-01-01 through 2026-01-01, one per calendar month.", context)
        self.assertIn("2016-01-01 through 2026-01-01, one per calendar year.", context)
        self.assertIn("market_timestamp: UTC midnight at the start of the index date.", context)
        self.assertIn("Today's UTC date is 2026-12-06.", context)
        self.assertIn("75 rows per query.", context)
        self.assertIn("up to 8 SQL attempts", context)

    def test_python_guidance_follows_the_advertised_tools(self) -> None:
        for python_enabled in (False, True):
            with self.subTest(python_enabled=python_enabled):
                tools = market_data_tools(bars_catalog(), python_enabled=python_enabled)
                context = market_data_context(
                    bars_catalog(),
                    {
                        "bars": Partitions(
                            PartitionPeriod.parse("P1M"), date(2026, 6, 1), date(2026, 12, 1)
                        )
                    },
                    tools=tools,
                    max_rows=75,
                    max_query_attempts=8,
                    max_python_attempts=3,
                )
                if python_enabled:
                    self.assertIn(f"Use {RUN_PYTHON_TOOL}", context)
                    self.assertIn(f"You have up to 3 {RUN_PYTHON_TOOL} attempts.", context)
                else:
                    self.assertNotIn(RUN_PYTHON_TOOL, context)
