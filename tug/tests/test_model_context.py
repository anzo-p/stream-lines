import unittest
from datetime import date

from tug.aws.bedrock import tool_config, tool_result
from tug.model_context.context import market_data_context
from tug.model_context.partitions import PartitionPeriod, Partitions
from tug.model_context.schemas import LATEST_VWAP_OUTPUT, QUERY_BARS_OUTPUT, RUN_PYTHON_OUTPUT
from tug.model_context.tools import (
    LATEST_VWAP_TOOL,
    QUERY_BARS_TOOL,
    RUN_PYTHON_TOOL,
    market_data_tools,
)


class ModelContextTests(unittest.TestCase):
    def test_tool_definitions_and_bedrock_envelopes(self) -> None:
        tools = market_data_tools("markets.bars")
        self.assertEqual(len(tools), 2)
        for tool, name, argument in zip(
            tools, ("query_bars", "latest_regular_bar_vwap"), ("sql", "ticker")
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
        tools = market_data_tools("markets.bars", python_enabled=True)
        output_schemas = {
            tool["name"]: tool["outputSchema"] for tool in tools if "outputSchema" in tool
        }
        self.assertEqual(
            output_schemas,
            {
                QUERY_BARS_TOOL: QUERY_BARS_OUTPUT,
                LATEST_VWAP_TOOL: LATEST_VWAP_OUTPUT,
                RUN_PYTHON_TOOL: RUN_PYTHON_OUTPUT,
            },
        )
        for tool in tool_config(tools)["tools"]:
            self.assertNotIn("outputSchema", tool["toolSpec"])

    def test_system_context_uses_dataset_columns_and_partition_range(self) -> None:
        tools = market_data_tools("markets.bars")
        columns = (
            ("market_timestamp", "timestamp"),
            ("ticker", "string"),
            ("partition_start", "string"),
        )
        context = market_data_context(
            "markets.bars",
            columns,
            Partitions(PartitionPeriod.parse("P1M"), date(2026, 6, 1), date(2026, 12, 1)),
            tools=tools,
            max_rows=75,
            max_query_attempts=8,
            today=date(2026, 12, 6),
        )
        self.assertIn(
            "markets.bars, with columns market_timestamp timestamp, ticker string, partition_start string.",
            context,
        )
        self.assertIn("Today's UTC date is 2026-12-06.", context)
        self.assertIn("2026-06-01 through 2026-12-01.", context)
        self.assertIn("75 rows per query.", context)
        self.assertIn("up to 8 SQL attempts", context)

        context = market_data_context(
            "markets.bars", columns[:-1], None, tools=tools, max_rows=75, max_query_attempts=8
        )
        self.assertNotIn("partition_start", context)

    def test_python_guidance_follows_the_advertised_tools(self) -> None:
        for python_enabled in (False, True):
            with self.subTest(python_enabled=python_enabled):
                tools = market_data_tools("markets.bars", python_enabled=python_enabled)
                context = market_data_context(
                    "markets.bars",
                    (),
                    None,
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
