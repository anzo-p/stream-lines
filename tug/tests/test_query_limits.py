import logging
import unittest
from datetime import date
from time import monotonic
from typing import Any, cast
from unittest.mock import MagicMock, Mock

from botocore.exceptions import ClientError
from fixtures import bars_catalog, published_glue

from tug.aws.athena import Athena
from tug.aws.bedrock import Bedrock, BedrockModel
from tug.aws.code_interpreter import CodeInterpreter
from tug.aws.guardrails import Guardrails
from tug.invocation import Invocation
from tug.model_context.instructions import FINAL_ANSWER, PYTHON_AFTER_SQL_LIMIT
from tug.model_context.partitions import PartitionPeriod, Partitions
from tug.model_context.sql.tables import AthenaTables
from tug.model_context.tools import LATEST_VWAP_TOOL, QUERY_ATHENA_TOOL, RUN_PYTHON_TOOL
from tug.workflow import MarketDataWorkflow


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


def query_result(query_id: str) -> dict[str, Any]:
    return {"query_id": query_id, "columns": ["count"], "rows": [["40"]]}


class QueryLimitsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.invocation = Invocation()
        self.client = Mock()
        self.athena = Mock()
        self.tables = Mock(catalog=bars_catalog())
        self.glue = published_glue(bars_catalog())
        self.guardrails = Mock()
        self.guardrails.prompt_injection_score.return_value = 0

    def answer(
        self,
        *,
        max_query_attempts: int,
        max_model_turns: int,
        interpreter: CodeInterpreter | None = None,
        tables: AthenaTables | None = None,
    ) -> tuple[str, dict[str, Any]]:
        workflow = MarketDataWorkflow(
            athena=cast(Athena, self.athena),
            glue=self.glue,
            bedrock=Bedrock(self.client),
            guardrails=cast(Guardrails, self.guardrails),
            guardrail_threshold=0.6,
            max_query_attempts=max_query_attempts,
            max_model_turns=max_model_turns,
            tables=tables if tables is not None else cast(AthenaTables, self.tables),
            logger=logging.getLogger("test-tug-query-limits"),
            interpreter=interpreter,
        )
        return workflow.answer(
            "Compare the two periods",
            monotonic() + 10,
            self.invocation,
            model=BedrockModel("fixture"),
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
        self.assertEqual(reply, {"answer": "40 bars in one period.", "query_ids": ["query-2"]})
        self.assertEqual(self.tables.query.call_count, 2)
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

    def test_a_tool_requested_on_the_final_model_turn_is_not_run(self) -> None:
        self.tables.query.return_value = query_result("query-1")
        self.client.converse.side_effect = [tool_turn("first query"), tool_turn("another query")]

        outcome, reply = self.answer(max_query_attempts=8, max_model_turns=2)

        self.assertEqual(outcome, "query_limit")
        self.assertEqual(reply["query_ids"], ["query-1"])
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

        outcome, reply = self.answer(max_query_attempts=4, max_model_turns=5)

        self.assertEqual(outcome, "answered")
        self.assertEqual(reply["query_ids"], [f"query-{index}" for index in range(4)])
        self.assertEqual(
            [query.args[0] for query in self.tables.query.call_args_list],
            [f"query {index}" for index in range(4)],
        )
        self.assertEqual(self.client.converse.call_count, 5)

    def test_latest_vwap_fast_path_formats_each_finding_without_another_model_call(self) -> None:
        tables = AthenaTables(bars_catalog())
        timestamp = "2026-12-04 20:30:00"
        bar = f"The latest regular-session 30-minute bar for NVDA started at {timestamp} UTC."
        cases: tuple[tuple[list[list[str | None]], str, str], ...] = (
            ([], "no_data", "No regular-session bars were found for NVDA."),
            ([[timestamp, None, None]], "no_data", f"{bar} Its VWAP is missing."),
            (
                [[timestamp, "138.32277", "139.01"]],
                "ambiguous_data",
                f"{bar} The source returned conflicting VWAPs.",
            ),
            ([[timestamp, "138.32277", "138.32277"]], "answered", f"{bar} Its VWAP was 138.32277."),
        )
        for rows, expected_outcome, expected_answer in cases:
            with self.subTest(outcome=expected_outcome, rows=rows):
                self.client.converse.reset_mock()
                self.client.converse.side_effect = [
                    tools_turn(("vwap", LATEST_VWAP_TOOL, {"ticker": "nvda"}))
                ]
                self.athena.execute.return_value = {"rows": rows, "query_id": "vwap-1"}
                self.invocation = Invocation()

                outcome, reply = self.answer(max_query_attempts=1, max_model_turns=3, tables=tables)

                self.assertEqual(outcome, expected_outcome)
                self.assertEqual(reply, {"answer": expected_answer, "query_ids": ["vwap-1"]})
                self.client.converse.assert_called_once()

    def test_latest_vwap_fast_path_preserves_athena_failure_details(self) -> None:
        tables = AthenaTables(bars_catalog())
        self.client.converse.side_effect = [
            tools_turn(("vwap", LATEST_VWAP_TOOL, {"ticker": "NVDA"}))
        ]
        self.athena.execute.return_value = {
            "error": "Source unavailable",
            "failure_code": "FAILED",
            "failure_summary": "The Athena query failed.",
            "query_id": "vwap-1",
        }

        outcome, reply = self.answer(max_query_attempts=1, max_model_turns=3, tables=tables)

        self.assertEqual(outcome, "no_evidence")
        self.assertEqual(
            reply,
            {
                "answer": "I couldn't verify an answer. The Athena query failed. Query ID vwap-1.",
                "query_ids": [],
            },
        )
        self.client.converse.assert_called_once()

    def test_vwap_falls_back_when_latest_partition_is_empty(self) -> None:
        tables = AthenaTables(bars_catalog())
        timestamp = "2026-11-30 20:30:00"
        execute = Mock(
            side_effect=[
                {"query_id": "latest", "rows": []},
                {"query_id": "history", "rows": [[timestamp, "138.32", "138.32"]]},
            ]
        )

        published = {
            "bars": Partitions(PartitionPeriod.parse("P1M"), date(2026, 6, 1), date(2026, 12, 1))
        }
        result = tables.latest_regular_bar_vwap("nvda", published, execute=execute)

        self.assertEqual(
            result,
            {
                "status": "found",
                "ticker": "NVDA",
                "bar_start_utc": timestamp,
                "vwap": "138.32",
                "query_id": "history",
            },
        )
        self.assertIn("partition_start = '2026-12-01'", execute.call_args_list[0].args[0])
        self.assertNotIn("partition_start", execute.call_args_list[1].args[0])

    def test_latest_vwap_is_available_in_a_later_mixed_tool_batch(self) -> None:
        tables = AthenaTables(bars_catalog())
        self.athena.execute.side_effect = [
            query_result("query-1"),
            {"query_id": "vwap-1", "rows": [["2026-12-04 20:30:00", "138.32277", "138.32277"]]},
            query_result("query-2"),
        ]
        self.client.converse.side_effect = [
            tool_turn("SELECT COUNT(*) FROM bars"),
            tools_turn(
                ("vwap", LATEST_VWAP_TOOL, {"ticker": "NVDA"}),
                ("count", QUERY_ATHENA_TOOL, {"sql": "SELECT COUNT(ticker) FROM bars"}),
            ),
            {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "Summary."}]}}},
        ]

        outcome, reply = self.answer(max_query_attempts=3, max_model_turns=5, tables=tables)

        self.assertEqual(outcome, "answered")
        self.assertEqual(reply["query_ids"], ["query-1", "vwap-1", "query-2"])
        self.assertEqual(self.invocation.summary(200)["sql_query_attempts"], 3)
        messages = self.client.converse.call_args.kwargs["messages"]
        result = messages[-1]["content"][0]["toolResult"]["content"][0]["json"]
        self.assertEqual(
            result,
            {
                "status": "found",
                "ticker": "NVDA",
                "bar_start_utc": "2026-12-04 20:30:00",
                "vwap": "138.32277",
                "query_id": "vwap-1",
            },
        )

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

        self.assertEqual(
            (outcome, reply), ("answered", {"answer": "40 bars.", "query_ids": ["query-1"]})
        )
        self.tables.query.assert_called_once()
        self.assertEqual(interpreter.run.call_count, 2)
        python_turn = self.client.converse.call_args_list[1].kwargs["messages"][-1]
        self.assertEqual(python_turn["content"][-1], {"text": PYTHON_AFTER_SQL_LIMIT})
        final_turn = self.client.converse.call_args.kwargs["messages"][-1]
        self.assertIn("error", final_turn["content"][0]["toolResult"]["content"][0]["json"])
        self.assertEqual(final_turn["content"][-1], {"text": FINAL_ANSWER})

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
        self.assertIn("output limit", reply["answer"])
        self.assertTrue(reply["answer"].endswith("**Partial answer**\n\n40 bars."))
        self.assertEqual(reply["query_ids"], ["query-1"])
        self.assertEqual(self.invocation.summary(200)["bedrock_stop_reason"], "max_tokens")

    def test_output_limit_can_be_reported_without_evidence_or_text(self) -> None:
        self.client.converse.return_value = {
            "stopReason": "max_tokens",
            "output": {"message": {"content": [{"text": "<thinking>unfinished"}]}},
        }

        outcome, reply = self.answer(max_query_attempts=1, max_model_turns=3)

        self.assertEqual(outcome, "model_output_limit")
        self.assertEqual(
            reply,
            {
                "answer": "The model reached its output limit before it could finish the answer.",
                "query_ids": [],
            },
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
        streams = [stream_with("Result: 40"), stream_with("Result: 41")]
        aws.invoke_code_interpreter.side_effect = [{"stream": stream} for stream in streams]
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))
        self.tables.query.return_value = query_result("query-1")
        python_turn = tool_turn("unused")
        call = python_turn["output"]["message"]["content"][0]["toolUse"]
        call.update(
            name="run_python",
            input={"query_ids": ["query-1"], "code": "print(athena_results['query-1']['rows'])"},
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

        self.assertEqual(
            (outcome, reply), ("answered", {"answer": "40 bars.", "query_ids": ["query-1"]})
        )
        # The rejected first call never reached AWS, so only the two real attempts did.
        self.assertEqual(aws.start_code_interpreter_session.call_count, 2)
        self.assertEqual(aws.stop_code_interpreter_session.call_count, 2)
        for stream in streams:
            stream.close.assert_called_once()
        request = aws.invoke_code_interpreter.call_args_list[0].kwargs
        self.assertEqual(request["name"], "executeCode")
        self.assertEqual(request["arguments"]["language"], "python")
        self.assertIn('"rows": [["40"]]', request["arguments"]["code"])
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
        stream.__iter__.return_value = iter(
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
                                    "code": "print(athena_results['query-1']['rows'])",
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

        self.assertEqual(
            (outcome, reply), ("answered", {"answer": "40 bars.", "query_ids": ["query-1"]})
        )
        aws.start_code_interpreter_session.assert_called_once()
        sent = self.client.converse.call_args_list[1].kwargs["messages"][-1]["content"]
        results_by_id = {entry["toolResult"]["toolUseId"]: entry["toolResult"] for entry in sent}
        self.assertNotIn("error", results_by_id["tool-sql"]["content"][0]["json"])
        self.assertEqual(results_by_id["tool-python"]["content"][0]["json"]["output"], "Result: 40")

    def test_python_stops_the_session_after_an_aws_error(self) -> None:
        aws = Mock()
        aws.start_code_interpreter_session.return_value = {"sessionId": "session1"}
        aws.invoke_code_interpreter.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "InvokeCodeInterpreter"
        )
        interpreter = CodeInterpreter(aws, "interpreter", logging.getLogger("test-tug-python"))
        with self.assertLogs("test-tug-python", level="WARNING"):
            result = interpreter.run("print(1)", {}, monotonic() + 10, self.invocation)
        self.assertIn("error", result)
        aws.stop_code_interpreter_session.assert_called_once()
