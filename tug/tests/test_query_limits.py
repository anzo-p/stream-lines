import json
import logging
import unittest
from itertools import pairwise
from time import monotonic
from typing import Any, cast
from unittest.mock import MagicMock, Mock, patch

from botocore.exceptions import ClientError
from fixtures import bars_catalog, published_glue
from jsonschema import Draft202012Validator

from tug.aws.athena import Athena, QueryResult, QueryRows, ResultTooLarge
from tug.aws.bedrock import Bedrock, BedrockModel, ModelBusy
from tug.aws.code_interpreter import CodeInterpreter
from tug.aws.guardrails import Guardrails
from tug.aws.live_settings import LiveSettings, LiveSettingsParameter
from tug.invocation import Invocation, RequestStopped
from tug.model_context.instructions import FINAL_ANSWER, MARKDOWN_ONLY, PYTHON_AFTER_SQL_LIMIT
from tug.model_context.publication import CatalogMismatch
from tug.model_context.schemas import RUN_PYTHON_OUTPUT
from tug.model_context.sql.tables import AthenaTables
from tug.model_context.tools import QUERY_ATHENA_TOOL, RUN_PYTHON_TOOL
from tug.prompt_screen import PromptScreen
from tug.published_tables import PublishedTables
from tug.workflow import EquityResearchWorkflow


def tool_turn(*queries: str) -> dict[str, Any]:
    return tools_turn(
        *((f"tool-{index}", QUERY_ATHENA_TOOL, {"sql": sql}) for index, sql in enumerate(queries))
    )


def tools_turn(*calls: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "stopReason": "tool_use",
        "output": {
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "toolUse": {
                            "toolUseId": identifier,
                            "name": name,
                            "input": arguments,
                        }
                    }
                    for identifier, name, arguments in calls
                ],
            }
        },
    }


def text_turn(text: str) -> dict[str, Any]:
    return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": text}]}}}


def query_result(query_id: str, *, truncated: bool = False) -> QueryRows:
    return QueryRows(query_id, ["count"], [["40"]], truncated)


class QueryLimitsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.invocation = Invocation()
        self.client = Mock()
        self.athena = Mock()
        self.athena.full_result.return_value = '"count"\n"40"\n'
        self.tables = Mock(catalog=bars_catalog())
        self.glue = published_glue(bars_catalog())
        self.guardrails = Mock()
        self.guardrails.prompt_injection_score.return_value = 0

    def answer(
        self,
        *,
        max_query_attempts: int,
        max_model_turns: int,
        max_python_sessions: int = 2,
        interpreter: CodeInterpreter | None = None,
    ) -> tuple[str, str]:
        workflow = self.workflow(
            max_query_attempts=max_query_attempts,
            max_model_turns=max_model_turns,
            max_python_sessions=max_python_sessions,
            interpreter=interpreter,
        )
        return workflow.answer(
            "Compare the two periods",
            self.invocation,
            model=BedrockModel("fixture"),
        )

    def workflow(
        self,
        *,
        max_query_attempts: int = 2,
        max_model_turns: int = 3,
        max_python_sessions: int = 2,
        interpreter: CodeInterpreter | None = None,
    ) -> EquityResearchWorkflow:
        return EquityResearchWorkflow(
            athena=cast(Athena, self.athena),
            bedrock=Bedrock(self.client),
            prompt_screen=PromptScreen(cast(Guardrails, self.guardrails), 0.6),
            published_tables=PublishedTables(self.glue, self.tables.catalog),
            tables=cast(AthenaTables, self.tables),
            logger=logging.getLogger("test-tug-query-limits"),
            interpreter=interpreter,
            live_settings=LiveSettingsParameter(
                defaults=LiveSettings(
                    max_query_attempts=max_query_attempts,
                    max_python_sessions=max_python_sessions,
                    max_model_turns=max_model_turns,
                )
            ),
        )

    def test_sql_budget_counts_rejections_and_reserves_a_final_turn(self) -> None:
        self.tables.query.side_effect = [ValueError("Invalid query"), query_result("query-2")]
        self.client.converse.side_effect = [
            tool_turn("invalid", "valid", "over budget"),
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40 bars in one period."}]}},
            },
        ]

        outcome, reply = self.answer(max_query_attempts=2, max_model_turns=5)

        self.assertEqual(outcome, "answered")
        self.assertEqual(reply, "40 bars in one period.")
        self.assertEqual(self.tables.query.call_count, 2)
        self.assertEqual(self.invocation.summary(200)["sql_query_attempts"], 2)
        self.assertEqual(self.client.converse.call_count, 2)
        final = self.client.converse.call_args.kwargs
        self.assertEqual(self.client.converse.call_args_list[0].kwargs["system"], final["system"])
        self.assertIn("toolConfig", final)
        content = final["messages"][-1]["content"]
        self.assertEqual(content[-1], {"text": FINAL_ANSWER})
        self.assertEqual(content[-2], {"text": "SQL attempts left: 0 of 2."})
        self.assertEqual(
            content[-3]["toolResult"]["content"][0]["json"],
            {
                "error": "Tool unavailable. Answer using the results already returned.",
            },
        )

    def test_a_tool_requested_on_the_final_model_turn_is_not_run(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [tool_turn("first query"), tool_turn("another query")]

        outcome, _ = self.answer(max_query_attempts=8, max_model_turns=2)

        self.assertEqual(outcome, "query_limit")
        self.assertEqual(self.tables.query.call_count, 1)
        self.assertEqual(self.client.converse.call_count, 2)
        self.assertEqual(
            self.client.converse.call_args.kwargs["messages"][-1]["content"][-1],
            {"text": FINAL_ANSWER},
        )

    def test_higher_budgets_allow_more_than_three_sql_attempts(self) -> None:
        self.tables.query.side_effect = [query_result(f"query-{index}") for index in range(4)]
        self.client.converse.side_effect = [
            *(tool_turn(f"query {index}") for index in range(4)),
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "Both periods covered."}]}},
            },
        ]

        outcome, _ = self.answer(max_query_attempts=4, max_model_turns=5)

        self.assertEqual(outcome, "answered")
        self.assertEqual(
            [query.args[0] for query in self.tables.query.call_args_list],
            [f"query {index}" for index in range(4)],
        )
        self.assertEqual(self.client.converse.call_count, 5)

    def test_python_can_finish_after_the_sql_budget(self) -> None:
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.return_value = query_result("query-1")
        python_arguments = {"code": "print(athena_results)", "query_ids": ["query-1"]}
        self.client.converse.side_effect = [
            tool_turn("first query"),
            tools_turn(
                ("over-budget", QUERY_ATHENA_TOOL, {"sql": "another query"}),
                ("python-1", RUN_PYTHON_TOOL, python_arguments),
                ("python-2", RUN_PYTHON_TOOL, python_arguments),
            ),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}},
        ]

        outcome, reply = self.answer(
            max_query_attempts=1, max_model_turns=4, interpreter=cast(CodeInterpreter, interpreter)
        )

        self.assertEqual((outcome, reply), ("answered", "40 bars."))
        self.tables.query.assert_called_once()
        self.assertEqual(interpreter.run.call_count, 2)
        python_turn = self.client.converse.call_args_list[1].kwargs["messages"][-1]
        self.assertEqual(python_turn["content"][-1], {"text": PYTHON_AFTER_SQL_LIMIT})
        final_turn = self.client.converse.call_args.kwargs["messages"][-1]
        self.assertIn("error", final_turn["content"][0]["toolResult"]["content"][0]["json"])
        self.assertEqual(final_turn["content"][-1], {"text": FINAL_ANSWER})

    def test_each_tool_result_tells_what_is_left_of_the_budget(self) -> None:
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.return_value = query_result("query-1")
        python_arguments = {"code": "print(athena_results)", "query_ids": ["query-1"]}
        self.client.converse.side_effect = [
            tool_turn("first query"),
            tools_turn(("python-1", RUN_PYTHON_TOOL, python_arguments)),
            text_turn("40 bars."),
        ]

        self.answer(
            max_query_attempts=3,
            max_model_turns=4,
            max_python_sessions=2,
            interpreter=cast(CodeInterpreter, interpreter),
        )

        sent = [
            call.kwargs["messages"][-1]["content"][-1]
            for call in self.client.converse.call_args_list
        ]
        self.assertEqual(
            sent[1:],
            [
                {"text": f"SQL attempts left: 2 of 3. {RUN_PYTHON_TOOL} sessions left: 2 of 2."},
                {"text": f"SQL attempts left: 2 of 3. {RUN_PYTHON_TOOL} sessions left: 1 of 2."},
            ],
        )

    def test_after_the_sql_limit_each_call_resends_the_last_one_unchanged(self) -> None:
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.return_value = query_result("query-1")
        python_arguments = {"code": "print(athena_results)", "query_ids": ["query-1"]}
        self.client.converse.side_effect = [
            tool_turn("first query"),
            tools_turn(("python-1", RUN_PYTHON_TOOL, python_arguments)),
            tools_turn(("python-2", RUN_PYTHON_TOOL, python_arguments)),
            text_turn("40 bars."),
        ]

        outcome, _ = self.answer(
            max_query_attempts=1,
            max_model_turns=5,
            max_python_sessions=3,
            interpreter=cast(CodeInterpreter, interpreter),
        )

        self.assertEqual(outcome, "answered")
        requests = [call.kwargs["messages"] for call in self.client.converse.call_args_list]
        for earlier, later in pairwise(requests):
            self.assertEqual(later[: len(earlier)], earlier)
        told = [
            block
            for message in requests[-1]
            for block in message["content"]
            if block == {"text": PYTHON_AFTER_SQL_LIMIT}
        ]
        self.assertEqual(len(told), 1)

    def test_output_limit_retains_evidence_and_labels_partial_text(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [
            tool_turn("query"),
            {
                "stopReason": "max_tokens",
                "output": {
                    "message": {"content": [{"text": "<thinking>hidden</thinking>40 bars."}]}
                },
            },
        ]

        outcome, reply = self.answer(max_query_attempts=1, max_model_turns=3)

        self.assertEqual(outcome, "model_output_limit")
        self.assertIn("output limit", reply)
        self.assertTrue(reply.endswith("**Partial answer**\n\n40 bars."))
        self.assertEqual(self.invocation.summary(200)["bedrock_stop_reason"], "max_tokens")

    def test_asks_once_for_markdown_in_place_of_html(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        html = "<table><tr><td>40</td></tr></table>"
        markdown = "| bars |\n|---|\n| 40 |"
        self.client.converse.side_effect = [
            tool_turn("query"),
            text_turn(html),
            text_turn(markdown),
        ]

        outcome, reply = self.answer(max_query_attempts=1, max_model_turns=4)

        self.assertEqual((outcome, reply), ("answered", markdown))
        self.assertEqual(
            self.client.converse.call_args.kwargs["messages"][-2:],
            [
                {"role": "assistant", "content": [{"text": html}]},
                {"role": "user", "content": [{"text": MARKDOWN_ONLY}]},
            ],
        )
        self.assertEqual(self.invocation.summary(200)["answer_markup"], "rewrite_requested")

    def test_removes_markup_that_the_rewrite_keeps(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [
            tool_turn("query"),
            text_turn("<b>40</b> bars ![chart](https://example.com/chart.png)"),
            text_turn("<b>40</b> bars."),
        ]

        outcome, reply = self.answer(max_query_attempts=2, max_model_turns=4)

        self.assertEqual((outcome, reply), ("answered", "40 bars."))
        self.assertEqual(self.invocation.summary(200)["answer_markup"], "removed")

    def test_removes_markup_from_an_answer_on_the_last_turn(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [tool_turn("query"), text_turn("<b>40</b> bars.")]

        outcome, reply = self.answer(max_query_attempts=2, max_model_turns=2)

        self.assertEqual((outcome, reply), ("answered", "40 bars."))
        self.assertEqual(self.client.converse.call_count, 2)

    def test_output_limit_can_be_reported_without_evidence_or_text(self) -> None:
        self.client.converse.return_value = {
            "stopReason": "max_tokens",
            "output": {"message": {"content": [{"text": "<thinking>unfinished"}]}},
        }

        outcome, reply = self.answer(max_query_attempts=1, max_model_turns=3)

        self.assertEqual(outcome, "model_output_limit")
        self.assertEqual(
            reply, "The model reached its output limit before it could finish the answer."
        )

    def test_python_uses_only_query_results_from_this_request(self) -> None:
        def stream_with(text: str) -> MagicMock:
            stream = MagicMock()
            stream.__iter__.return_value = iter(
                [{"result": {"content": [{"type": "text", "text": text}]}}]
            )
            return stream

        aws = Mock()
        aws.start_code_interpreter_session.return_value = {"sessionId": "session1"}
        streams = [stream_with(text) for text in ("Written", "Result: 40", "Written", "Result: 41")]
        aws.invoke_code_interpreter.side_effect = [{"stream": stream} for stream in streams]
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))
        self.tables.query.return_value = query_result("query-1")
        python_turn = tool_turn("unused")
        call = python_turn["output"]["message"]["content"][0]["toolUse"]
        call.update(
            name="run_python",
            input={"query_ids": ["query-1"], "code": "print(athena_results['query-1'])"},
        )
        self.client.converse.side_effect = [
            python_turn,  # Rejected: query-1 doesn't exist yet. Must not spend an attempt.
            tool_turn("select count(*)"),
            python_turn,  # First real attempt.
            python_turn,  # Second real attempt.
            python_turn,  # Refused: the budget of 2 real attempts is now spent.
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40 bars."}]}},
            },
        ]

        outcome, reply = self.answer(
            max_query_attempts=8, max_model_turns=6, interpreter=interpreter
        )

        self.assertEqual((outcome, reply), ("answered", "40 bars."))
        # The rejected first call never reached AWS, so only the two real attempts did.
        self.assertEqual(aws.start_code_interpreter_session.call_count, 2)
        self.assertEqual(aws.stop_code_interpreter_session.call_count, 2)
        for stream in streams:
            stream.close.assert_called_once()
        write, execute = [call.kwargs for call in aws.invoke_code_interpreter.call_args_list[:2]]
        self.assertEqual(write["name"], "writeFiles")
        self.assertEqual(
            write["arguments"], {"content": [{"path": "query-1.csv", "text": '"count"\n"40"\n'}]}
        )
        self.assertEqual(execute["name"], "executeCode")
        self.assertEqual(execute["arguments"]["language"], "python")
        self.assertIn('{"query-1": "query-1.csv"}', execute["arguments"]["code"])
        first_result = self.client.converse.call_args_list[3].kwargs["messages"][-1]
        self.assertEqual(
            first_result["content"][0]["toolResult"]["content"][0]["json"]["output"],
            "Result: 40",
        )
        second_result = self.client.converse.call_args_list[4].kwargs["messages"][-1]
        self.assertEqual(
            second_result["content"][0]["toolResult"]["content"][0]["json"]["output"],
            "Result: 41",
        )
        refused = self.client.converse.call_args_list[5].kwargs["messages"][-1]
        self.assertIn(
            "Tool unavailable",
            refused["content"][0]["toolResult"]["content"][0]["json"]["error"],
        )

    def test_run_python_sees_a_query_athena_result_from_earlier_in_the_same_turn(self) -> None:
        aws = Mock()
        aws.start_code_interpreter_session.return_value = {"sessionId": "session1"}
        stream = MagicMock()
        stream.__iter__.side_effect = lambda: iter(
            [{"result": {"content": [{"type": "text", "text": "Result: 40"}]}}]
        )
        aws.invoke_code_interpreter.return_value = {"stream": stream}
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))
        self.tables.query.return_value = query_result("query-1")
        # run_python is listed before query_athena. The fix must not depend on the model
        # happening to order same-turn calls one way.
        mixed_turn = {
            "stopReason": "tool_use",
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "toolUse": {
                                "toolUseId": "tool-python",
                                "name": "run_python",
                                "input": {
                                    "query_ids": ["query-1"],
                                    "code": "print(athena_results['query-1'])",
                                },
                            }
                        },
                        {
                            "toolUse": {
                                "toolUseId": "tool-sql",
                                "name": "query_athena",
                                "input": {"sql": "select count(*)"},
                            }
                        },
                    ],
                }
            },
        }
        self.client.converse.side_effect = [
            mixed_turn,
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40 bars."}]}},
            },
        ]

        outcome, reply = self.answer(
            max_query_attempts=8, max_model_turns=4, interpreter=interpreter
        )

        self.assertEqual((outcome, reply), ("answered", "40 bars."))
        aws.start_code_interpreter_session.assert_called_once()
        sent = self.client.converse.call_args_list[1].kwargs["messages"][-1]["content"]
        results_by_id = {
            entry["toolResult"]["toolUseId"]: entry["toolResult"]
            for entry in sent
            if "toolResult" in entry
        }
        self.assertNotIn("error", results_by_id["tool-sql"]["content"][0]["json"])
        self.assertEqual(results_by_id["tool-python"]["content"][0]["json"]["output"], "Result: 40")

    def test_reports_each_step(self) -> None:
        updates: list[str] = []
        self.invocation.report_progress = updates.append
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.side_effect = [
            ValueError("Invalid query"),
            query_result("query-2", truncated=True),
        ]
        throttled = ClientError({"Error": {"Code": "ThrottlingException"}}, "Converse")
        self.client.converse.side_effect = [
            throttled,
            tools_turn(
                ("sql-1", QUERY_ATHENA_TOOL, {"sql": "invalid"}),
                ("sql-2", QUERY_ATHENA_TOOL, {"sql": "valid"}),
                ("python", RUN_PYTHON_TOOL, {"code": "print(1)", "query_ids": ["query-2"]}),
            ),
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40 bars."}]}},
                "usage": {"inputTokens": 1200, "outputTokens": 34},
            },
        ]

        with patch.object(Invocation, "pause"), patch("tug.aws.bedrock.uniform", return_value=2):
            self.answer(
                max_query_attempts=4,
                max_model_turns=4,
                interpreter=cast(CodeInterpreter, interpreter),
            )

        self.assertEqual(
            updates,
            [
                "Checking the prompt",
                "Answering in guided mode",
                "Asking fixture, turn 1 (max 4)",
                "The model is busy. Trying again in 2 s",
                "The model replied after 0 s",
                "Running query 1 (max 4)",
                "Query 1 was rejected",
                "Running query 2 (max 4)",
                "Query 2 returned more than 1 rows",
                "Running Python session 1 (max 2)",
                "Python finished",
                "Asking fixture, turn 2 (max 4)",
                "The model replied after 0 s and wrote 34 tokens",
                "2 model calls: 1,200 tokens in, 34 out",
            ],
        )

    def test_tells_and_logs_each_limit_it_reaches(self) -> None:
        updates: list[str] = []
        self.invocation.report_progress = updates.append
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.return_value = query_result("query-1")
        python = {"code": "print(1)", "query_ids": ["query-1"]}
        self.client.converse.side_effect = [
            tool_turn("query"),
            tools_turn(("python", RUN_PYTHON_TOOL, python)),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}},
        ]

        with self.assertLogs("test-tug-query-limits", level="WARNING") as logs:
            outcome, _ = self.answer(
                max_query_attempts=1,
                max_python_sessions=1,
                max_model_turns=3,
                interpreter=cast(CodeInterpreter, interpreter),
            )

        self.assertEqual(outcome, "answered")
        limits = ["query_attempts", "python_sessions", "model_turns"]
        self.assertEqual(self.invocation.summary(200)["limits_reached"], limits)
        self.assertEqual(
            [update for update in updates if update.startswith("No more")],
            [
                "No more queries available",
                "No more Python sessions available",
                "No more model turns available",
            ],
        )
        self.assertEqual(
            [message.split(":")[-1] for message in logs.output],
            [
                f"Reached the {limit} limit (request_id={self.invocation.request_id})"
                for limit in limits
            ],
        )

    def test_reports_no_limit_that_was_not_reached(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [
            tool_turn("query"),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}},
        ]

        self.answer(max_query_attempts=2, max_model_turns=3)

        self.assertEqual(self.invocation.summary(200)["limits_reached"], [])
        self.assertIsNone(self.invocation.summary(200)["answer_markup"])

    def test_adds_up_the_tokens_of_every_model_call(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        answer = {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40."}]}}}
        self.client.converse.side_effect = [
            {**tool_turn("query"), "usage": {"inputTokens": 900, "outputTokens": 40}},
            {
                **answer,
                "usage": {
                    "inputTokens": 120,
                    "outputTokens": 25,
                    "cacheReadInputTokens": 800,
                    "cacheWriteInputTokens": 30,
                },
            },
        ]

        self.answer(max_query_attempts=2, max_model_turns=3)

        summary = self.invocation.summary(200)
        self.assertEqual(
            [summary[f"bedrock_{kind}_tokens"] for kind in ("input", "output")], [1020, 65]
        )
        self.assertEqual(
            [summary[f"bedrock_cache_{kind}_tokens"] for kind in ("read", "write")], [800, 30]
        )

    def test_stops_before_the_next_step_once_the_request_has_ended(self) -> None:
        def stop_during_the_first_query(update: str) -> None:
            if update == "Running query 1 (max 4)":
                self.invocation.stop()

        self.invocation.report_progress = stop_during_the_first_query
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [tool_turn("first", "second"), text_turn("40 bars.")]

        with self.assertRaises(RequestStopped):
            self.answer(max_query_attempts=4, max_model_turns=4)

        self.assertEqual(self.tables.query.call_count, 1)
        self.assertEqual(self.client.converse.call_count, 1)

    def test_reads_glue_again_only_after_a_few_minutes(self) -> None:
        self.client.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "40."}]}},
        }
        workflow = self.workflow()

        def ask() -> None:
            workflow.answer("q", Invocation(), model=BedrockModel("fixture"))

        ask()
        ask()
        self.assertEqual(self.glue.get_table.call_count, 1)
        with patch("tug.published_tables.MAX_AGE_SECONDS", 0):
            ask()
        self.assertEqual(self.glue.get_table.call_count, 2)

    def test_keeps_no_glue_read_that_disagrees_with_the_protocol(self) -> None:
        self.client.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "40."}]}},
        }
        workflow = self.workflow()
        catalog = bars_catalog()
        self.glue.get_table.side_effect = published_glue(catalog, bars=None).get_table.side_effect

        with self.assertRaises(CatalogMismatch):
            workflow.answer("q", Invocation(), model=BedrockModel("fixture"))
        self.glue.get_table.side_effect = published_glue(catalog).get_table.side_effect
        workflow.answer("q", Invocation(), model=BedrockModel("fixture"))

        self.assertEqual(self.glue.get_table.call_count, 2)

    def test_marks_the_prompt_for_caching_only_for_models_that_cache(self) -> None:
        self.client.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "40."}]}},
        }
        systems = []
        for cache_prompt in (True, False):
            model = BedrockModel("fixture", cache_prompt=cache_prompt)
            conversation = Bedrock(self.client).start_conversation("q", "rules", (), model=model)
            conversation.next_turn(Invocation())
            systems.append(self.client.converse.call_args.kwargs["system"])

        self.assertEqual(
            systems,
            [[{"text": "rules"}, {"cachePoint": {"type": "default"}}], [{"text": "rules"}]],
        )

    def test_keeps_the_tokens_and_sizes_of_each_model_call(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        sql, reasoning = "SELECT COUNT(*) FROM bars", "Count the bars first."
        self.client.converse.side_effect = [
            {
                "stopReason": "tool_use",
                "output": {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"reasoningContent": {"reasoningText": {"text": reasoning}}},
                            {"reasoningContent": {"redactedContent": b"hidden"}},
                            {
                                "toolUse": {
                                    "toolUseId": "tool-0",
                                    "name": QUERY_ATHENA_TOOL,
                                    "input": {"sql": sql},
                                }
                            },
                        ],
                    }
                },
                "usage": {"inputTokens": 3, "outputTokens": 40, "cacheWriteInputTokens": 900},
            },
            {
                **text_turn("40."),
                "usage": {
                    "outputTokens": 5,
                    "cacheReadInputTokens": 900,
                    "cacheWriteInputTokens": 60,
                },
            },
        ]

        self.answer(max_query_attempts=2, max_model_turns=3)

        first_request, second_request = (
            call.kwargs for call in self.client.converse.call_args_list
        )
        first, second = self.invocation.model_call_lines()
        self.assertEqual(
            (first["call"], first["tools"], first["stop_reason"]),
            (1, [QUERY_ATHENA_TOOL], "tool_use"),
        )
        self.assertEqual(
            [first[f"bedrock_{kind}_tokens"] for kind in ("input", "output", "cache_write")],
            [3, 40, 900],
        )
        self.assertEqual(
            first["new_input_chars"],
            sum(
                len(block["text"])
                for message in first_request["messages"]
                for block in message["content"]
            ),
        )
        self.assertEqual(
            (
                first["reasoning_chars"],
                first["redacted_reasoning_bytes"],
                first["tool_input_chars"],
            ),
            (len(reasoning), len(b"hidden"), len(json.dumps({"sql": sql}))),
        )
        self.assertEqual((second["call"], second["tools"], second["text_chars"]), (2, [], 3))
        self.assertEqual(
            second["new_input_chars"],
            sum(
                len(block["text"])
                if "text" in block
                else len(json.dumps(block["toolResult"]["content"]))
                for block in second_request["messages"][-1]["content"]
            ),
        )
        self.assertNotIn(sql, json.dumps([first, second]))

    def test_tells_how_many_tokens_came_from_the_cache(self) -> None:
        updates: list[str] = []
        self.invocation.report_progress = updates.append
        self.client.converse.side_effect = [
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "40."}]}},
                "usage": {"inputTokens": 100, "outputTokens": 5, "cacheReadInputTokens": 11000},
            }
        ]

        self.answer(max_query_attempts=2, max_model_turns=3)

        self.assertEqual(updates[-1], "1 model call: 100 tokens in, 5 out, 11,000 from cache")

    def test_counts_no_tokens_when_bedrock_reports_none(self) -> None:
        self.client.converse.side_effect = [
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40."}]}}}
        ]

        self.answer(max_query_attempts=2, max_model_turns=3)

        summary = self.invocation.summary(200)
        self.assertEqual(summary["bedrock_input_tokens"] + summary["bedrock_output_tokens"], 0)

    def test_a_throttled_model_call_is_retried(self) -> None:
        throttled = ClientError({"Error": {"Code": "ThrottlingException"}}, "Converse")
        self.tables.query.return_value = query_result("query-1")
        answer = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "40 bars."}]}},
        }
        self.client.converse.side_effect = [throttled, throttled, tool_turn("query"), answer]

        with patch.object(Invocation, "pause") as pause:
            outcome, _ = self.answer(max_query_attempts=2, max_model_turns=3)

        self.assertEqual(outcome, "answered")
        self.assertEqual(pause.call_count, 2)

    def test_a_throttled_model_call_is_not_retried_past_the_deadline(self) -> None:
        self.client.converse.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException", "Message": "Too many tokens"}}, "Converse"
        )
        conversation = Bedrock(self.client).start_conversation(
            "Question", "Instructions", [], model=BedrockModel("fixture")
        )

        nearly_out_of_time = Invocation()
        nearly_out_of_time.deadline = monotonic() + 0.5

        with (
            patch.object(Invocation, "pause") as pause,
            self.assertRaisesRegex(ModelBusy, "ThrottlingException: Too many tokens"),
        ):
            conversation.next_turn(nearly_out_of_time)

        pause.assert_not_called()
        self.client.converse.assert_called_once()

    def test_logs_why_the_sql_was_rejected(self) -> None:
        self.tables.query.side_effect = ValueError("Use one SELECT query.")
        self.client.converse.side_effect = [
            tool_turn("invalid"),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "None."}]}}},
        ]

        with self.assertLogs("test-tug-query-limits", level="WARNING") as logs:
            self.answer(max_query_attempts=2, max_model_turns=3)

        self.assertIn("Use one SELECT query.", " ".join(logs.output))

    def python_after_two_queries(self, arguments: dict[str, Any]) -> tuple[Mock, list[str]]:
        """Runs one Python call after two queries with rows, query-1 and query-2. Returns the
        interpreter and the logged warnings."""
        interpreter = Mock()
        interpreter.run.return_value = {"output": "40", "truncated": False}
        self.tables.query.side_effect = [query_result("query-1"), query_result("query-2")]
        self.client.converse.side_effect = [
            tool_turn("first", "second"),
            tools_turn(("python", RUN_PYTHON_TOOL, arguments)),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}},
        ]
        with self.assertLogs("test-tug-query-limits", level="WARNING") as logs:
            self.answer(
                max_query_attempts=4,
                max_model_turns=4,
                interpreter=cast(CodeInterpreter, interpreter),
            )
        return interpreter, logs.output

    def python_result(self) -> dict[str, Any]:
        sent = self.client.converse.call_args.kwargs["messages"][-1]["content"][0]
        return cast(dict[str, Any], sent["toolResult"]["content"][0]["json"])

    def test_a_python_call_without_query_ids_gets_the_results_its_code_names(self) -> None:
        code = "print(athena_results['query-1'].describe())"

        interpreter, logs = self.python_after_two_queries({"code": code})

        self.assertEqual(
            [call.args[0] for call in self.athena.full_result.call_args_list], ["query-1"]
        )
        self.assertEqual(interpreter.run.call_args.args[0], code)
        self.assertEqual(self.python_result()["output"], "40")
        self.assertIn("named in its code", " ".join(logs))

    def test_a_python_call_without_query_ids_gets_the_latest_result_if_its_code_names_none(
        self,
    ) -> None:
        interpreter, logs = self.python_after_two_queries({"code": "print(len(athena_results))"})

        self.assertEqual(
            [call.args[0] for call in self.athena.full_result.call_args_list], ["query-2"]
        )
        interpreter.run.assert_called_once()
        self.assertIn("the latest result", " ".join(logs))

    def test_an_empty_python_call_may_not_have_been_valid_json(self) -> None:
        interpreter, logs = self.python_after_two_queries({})

        interpreter.run.assert_not_called()
        self.assertIn("arrived empty", self.python_result()["error"])
        self.assertIn("input_keys=[]", " ".join(logs))

    def test_a_python_call_with_unknown_query_ids_is_told_which_to_pass(self) -> None:
        interpreter, logs = self.python_after_two_queries(
            {"code": "print(1)", "query_ids": ["query-9"]}
        )

        interpreter.run.assert_not_called()
        self.assertEqual(
            self.python_result()["error"],
            f"Pass query_ids with one or two {QUERY_ATHENA_TOOL} IDs that have rows: "
            "query-1, query-2.",
        )
        self.assertIn("input_keys=['code', 'query_ids']", " ".join(logs))

    def test_a_result_too_large_for_python_goes_back_to_the_model(self) -> None:
        interpreter = Mock()
        self.tables.query.return_value = query_result("query-1")
        self.athena.full_result.side_effect = ResultTooLarge
        self.client.converse.side_effect = [
            tool_turn("query"),
            tools_turn(("python", RUN_PYTHON_TOOL, {"code": "print(1)", "query_ids": ["query-1"]})),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}},
        ]

        self.answer(
            max_query_attempts=4, max_model_turns=4, interpreter=cast(CodeInterpreter, interpreter)
        )

        interpreter.run.assert_not_called()
        sent = self.client.converse.call_args.kwargs["messages"][-1]["content"][0]
        self.assertIn("too large", sent["toolResult"]["content"][0]["json"]["error"])

    def test_python_output_past_the_limit_is_cut_with_a_note_on_how_much_was_printed(self) -> None:
        def stream_with(text: str) -> MagicMock:
            stream = MagicMock()
            stream.__iter__.return_value = iter(
                [{"result": {"content": [{"type": "text", "text": text}]}}]
            )
            return stream

        printed = "1234567890" * 300
        aws = Mock()
        aws.start_code_interpreter_session.return_value = {"sessionId": "session1"}
        aws.invoke_code_interpreter.side_effect = [
            {"stream": stream_with("Written")},
            {"stream": stream_with(printed)},
        ]
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))

        result = interpreter.run("print(numbers)", {}, self.invocation)

        self.assertEqual((result["output"], result["truncated"]), (printed[:2_500], True))
        self.assertIn("printed 3,000 characters", result["truncation_note"])
        Draft202012Validator(RUN_PYTHON_OUTPUT).validate(result)

    def test_python_stops_the_session_after_an_aws_error(self) -> None:
        aws = Mock()
        aws.start_code_interpreter_session.return_value = {"sessionId": "session1"}
        aws.invoke_code_interpreter.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "InvokeCodeInterpreter"
        )
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))
        with self.assertLogs("test-tug-python", level="WARNING"):
            result = interpreter.run("print(1)", {}, self.invocation)
        self.assertIn("error", result)
        aws.stop_code_interpreter_session.assert_called_once()

    def test_sql_that_athena_cannot_parse_goes_back_to_the_model(self) -> None:
        def refuse(code: str) -> ClientError:
            response = {
                "Error": {"Code": "InvalidRequestException", "Message": "line 1:25: mismatched"},
                "AthenaErrorCode": code,
            }
            return ClientError(cast(Any, response), "StartQueryExecution")

        client = Mock()
        athena = Athena(client, s3=Mock(), workgroup="test", logger=logging.getLogger("test"))

        def execute() -> QueryResult:
            return athena.execute(
                f"SELECT {client.start_query_execution.call_count}",
                Invocation(),
                database="markets",
                catalog="AwsDataCatalog",
                max_shown_rows=10,
                max_shown_bytes=1000,
            )

        client.start_query_execution.side_effect = refuse("MALFORMED_QUERY")
        with self.assertRaisesRegex(ValueError, "line 1:25: mismatched"):
            execute()
        client.start_query_execution.side_effect = refuse("INVALID_INPUT")
        with self.assertRaises(ClientError):
            execute()
