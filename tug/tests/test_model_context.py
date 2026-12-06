import unittest
from datetime import date

from tug.aws.bedrock import tool_config, tool_result
from tug.mc.context import market_data_context
from tug.mc.tools import market_data_tools
from tug.models.semi_hourly_bar.partitions import BarPartitions


class ModelContextTests(unittest.TestCase):
    def test_tool_definitions_and_bedrock_envelopes(self):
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
                    {"toolSpec": {**tool, "inputSchema": {"json": tool["inputSchema"]}}}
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

    def test_system_context_uses_dataset_columns_and_partition_range(self):
        columns = (
            ("market_timestamp", "timestamp"),
            ("ticker", "string"),
            ("partition_start", "string"),
        )
        context = market_data_context(
            "markets.bars",
            columns,
            BarPartitions(date(2026, 6, 1), date(2026, 12, 1)),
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
            "markets.bars", columns[:-1], None, max_rows=75, max_query_attempts=8
        )
        self.assertNotIn("partition_start", context)
