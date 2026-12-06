import logging
import unittest
from time import monotonic
from unittest.mock import Mock

from tug.aws.bedrock import Bedrock, BedrockModel
from tug.invocation import Invocation
from tug.mc.instructions import FINAL_ANSWER
from tug.workflow import MarketDataWorkflow


def tool_turn(*queries):
    return {
        "stopReason": "tool_use",
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "toolUse": {
                            "toolUseId": f"tool-{index}",
                            "name": "query_bars",
                            "input": {"sql": sql},
                        }
                    }
                    for index, sql in enumerate(queries)
                ],
            }
        },
    }


def query_result(query_id):
    return {"query_id": query_id, "columns": ["count"], "rows": [["40"]]}


class QueryLimitsTests(unittest.TestCase):
    def setUp(self):
        self.invocation = Invocation()
        self.client = Mock()
        self.bars = Mock(database="markets", table="bars")
        self.glue = Mock()
        self.glue.get_table.return_value = {"Table": {"StorageDescriptor": {"Columns": []}}}
        self.guardrails = Mock()
        self.guardrails.prompt_injection_score.return_value = 0

    def answer(self, *, max_query_attempts, max_model_turns):
        workflow = MarketDataWorkflow(
            glue=self.glue,
            bedrock=Bedrock(self.client),
            guardrails=self.guardrails,
            guardrail_threshold=0.6,
            max_query_attempts=max_query_attempts,
            max_model_turns=max_model_turns,
            bars=self.bars,
            logger=logging.getLogger("test-tug-query-limits"),
        )
        return workflow.answer(
            "Compare the two periods",
            monotonic() + 10,
            self.invocation,
            model=BedrockModel("fixture"),
        )

    def test_sql_budget_counts_rejections_and_reserves_a_final_turn(self):
        self.bars.query_bars.side_effect = [ValueError("Invalid query"), query_result("query-2")]
        self.client.converse.side_effect = [
            tool_turn("invalid", "valid", "over budget"),
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40 bars in one period."}]}},
            },
        ]

        outcome, reply = self.answer(max_query_attempts=2, max_model_turns=5)

        self.assertEqual(outcome, "answered")
        self.assertEqual(reply, {"answer": "40 bars in one period.", "query_ids": ["query-2"]})
        self.assertEqual(self.bars.query_bars.call_count, 2)
        self.assertEqual(self.invocation.summary(200)["sql_query_attempts"], 2)
        self.assertEqual(self.client.converse.call_count, 2)
        final = self.client.converse.call_args.kwargs
        self.assertEqual(self.client.converse.call_args_list[0].kwargs["system"], final["system"])
        self.assertIn("toolConfig", final)
        content = final["messages"][-1]["content"]
        self.assertEqual(content[-1], {"text": FINAL_ANSWER})
        self.assertEqual(
            content[-2]["toolResult"]["content"][0]["json"],
            {
                "error": "Tool unavailable. Answer using the results already returned.",
            },
        )

    def test_a_tool_requested_on_the_final_model_turn_is_not_run(self):
        self.bars.query_bars.return_value = query_result("query-1")
        self.client.converse.side_effect = [tool_turn("first query"), tool_turn("another query")]

        outcome, reply = self.answer(max_query_attempts=8, max_model_turns=2)

        self.assertEqual(outcome, "query_limit")
        self.assertEqual(reply["query_ids"], ["query-1"])
        self.assertEqual(self.bars.query_bars.call_count, 1)
        self.assertEqual(self.client.converse.call_count, 2)
        self.assertEqual(
            self.client.converse.call_args.kwargs["messages"][-1]["content"][-1],
            {"text": FINAL_ANSWER},
        )

    def test_higher_budgets_allow_more_than_three_sql_attempts(self):
        self.bars.query_bars.side_effect = [query_result(f"query-{index}") for index in range(4)]
        self.client.converse.side_effect = [
            *(tool_turn(f"query {index}") for index in range(4)),
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "Both periods covered."}]}},
            },
        ]

        outcome, reply = self.answer(max_query_attempts=4, max_model_turns=5)

        self.assertEqual(outcome, "answered")
        self.assertEqual(reply["query_ids"], [f"query-{index}" for index in range(4)])
        self.assertEqual(
            [query.args[0] for query in self.bars.query_bars.call_args_list],
            [f"query {index}" for index in range(4)],
        )
        self.assertEqual(self.client.converse.call_count, 5)
