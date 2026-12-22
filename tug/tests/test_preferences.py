import logging
import unittest
from time import monotonic
from typing import Any, cast
from unittest.mock import Mock

import boto3
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber
from fixtures import bars_catalog, published_glue

from tug.aws.athena import Athena
from tug.aws.bedrock import Bedrock, BedrockModel
from tug.aws.guardrails import Guardrails
from tug.aws.memory import MAX_PREFERENCE_CHARS, MAX_PREFERENCES, PreferenceMemory
from tug.invocation import Invocation
from tug.model_context.instructions import PREFERENCES
from tug.model_context.sql.tables import AthenaTables
from tug.workflow import EquityResearchWorkflow

ACTOR_ID = "9f2c4e81b7d05a63c1e8f4a29b6d03e7a5c8f1b4e2d79a06c3b5e8f1a4d7c2b9"
MEMORY_ID = "equity_research_preferences-a1B2c3D4e5"
PROMPT = "How many bars were there?"
ANSWER = "40 bars"
PREFERENCE = "Prefers answers as tables"
PREFERRED = f"{PREFERENCES}\n- {PREFERENCE}"


def answering_workflow(
    memory: Mock | None, guardrail_score: float = 0
) -> tuple[EquityResearchWorkflow, Mock, Mock]:
    """Tug with AWS faked, answering PROMPT from one query, and its model and guardrail clients."""
    athena_client = Mock()
    athena_client.start_query_execution.return_value = {"QueryExecutionId": "fixture-query"}
    athena_client.get_query_execution.return_value = {
        "QueryExecution": {"Status": {"State": "SUCCEEDED"}}
    }
    athena_client.get_query_results.return_value = {
        "ResultSet": {
            "ResultSetMetadata": {"ColumnInfo": [{"Name": "count"}]},
            "Rows": [{"Data": [{"VarCharValue": "count"}]}, {"Data": [{"VarCharValue": "40"}]}],
        }
    }
    logger = logging.getLogger("test-tug")
    query = {
        "toolUse": {
            "name": "query_athena",
            "toolUseId": "fixture",
            "input": {"sql": "SELECT count(*) FROM bars WHERE ticker = 'NVDA'"},
        }
    }
    model = Mock()
    model.converse.side_effect = [
        {
            "stopReason": "tool_use",
            "output": {"message": {"role": "assistant", "content": [query]}},
        },
        {"stopReason": "end_turn", "output": {"message": {"content": [{"text": ANSWER}]}}},
    ]
    guardrails = Mock(spec=Guardrails)
    guardrails.prompt_injection_score.return_value = guardrail_score
    workflow = EquityResearchWorkflow(
        athena=Athena(athena_client, s3=Mock(), workgroup="fixture", logger=logger),
        glue=published_glue(bars_catalog()),
        bedrock=Bedrock(model),
        guardrails=cast(Guardrails, guardrails),
        guardrail_threshold=0.6,
        max_query_attempts=8,
        max_python_sessions=2,
        max_model_turns=10,
        tables=AthenaTables(bars_catalog()),
        logger=logger,
        memory=cast(PreferenceMemory, memory),
    )
    return workflow, model, guardrails


def remembering(*preferences: str) -> Mock:
    memory = Mock(spec=PreferenceMemory)
    memory.preferences.return_value = list(preferences)
    return memory


def ask(
    workflow: EquityResearchWorkflow, actor_id: str | None
) -> tuple[str, Invocation, list[str]]:
    invocation = Invocation()
    updates: list[str] = []
    invocation.report_progress = updates.append
    outcome, reply = workflow.answer(
        PROMPT,
        monotonic() + 60,
        invocation,
        model=BedrockModel("fixture", temperature=0),
        actor_id=actor_id,
    )
    if outcome == "answered":
        assert reply["answer"] == ANSWER
    return outcome, invocation, updates


def question(model: Mock) -> dict[str, Any]:
    """The last message of the first model call: the question with what Tug put beside it."""
    return cast(dict[str, Any], model.converse.call_args_list[0].kwargs["messages"][-1])


class PreferenceTests(unittest.TestCase):
    def test_answers_with_the_users_preferences_and_keeps_the_answer_for_more(self) -> None:
        memory = remembering(PREFERENCE)
        workflow, model, guardrails = answering_workflow(memory)

        outcome, invocation, updates = ask(workflow, ACTOR_ID)

        self.assertEqual(outcome, "answered")
        memory.preferences.assert_called_once_with(ACTOR_ID, PROMPT)
        guardrails.prompt_injection_score.assert_called_once_with(
            PROMPT, turns=(), beside_prompt=[PREFERENCE]
        )
        self.assertEqual(question(model)["content"], [{"text": PROMPT}, {"text": PREFERRED}])
        memory.keep.assert_called_once_with(ACTOR_ID, PROMPT, ANSWER)
        self.assertEqual(updates[0], "Using 1 preference from earlier questions")
        summary = invocation.summary(200)
        self.assertEqual((summary["preferences_used"], summary["kept_in_memory"]), (1, True))
        self.assertNotIn("tables", str(summary))

    def test_answers_as_no_one_in_particular_without_an_actor(self) -> None:
        memory = remembering(PREFERENCE)
        workflow, model, guardrails = answering_workflow(memory)

        outcome, invocation, _ = ask(workflow, None)

        self.assertEqual(outcome, "answered")
        self.assertEqual(memory.mock_calls, [])
        guardrails.prompt_injection_score.assert_called_once_with(
            PROMPT, turns=(), beside_prompt=[]
        )
        self.assertEqual(question(model)["content"], [{"text": PROMPT}])
        self.assertEqual(invocation.summary(200)["kept_in_memory"], False)

    def test_keeps_no_prompt_that_it_blocks(self) -> None:
        memory = remembering()
        workflow, model, _ = answering_workflow(memory, guardrail_score=0.9)

        outcome, invocation, updates = ask(workflow, ACTOR_ID)

        self.assertEqual(outcome, "prompt_blocked")
        memory.keep.assert_not_called()
        model.converse.assert_not_called()
        self.assertNotIn("preference", " ".join(updates))
        self.assertEqual(invocation.summary(200)["preferences_used"], 0)

    def test_answers_even_when_the_memory_fails(self) -> None:
        memory = remembering()
        failure = ClientError({"Error": {"Code": "ThrottlingException"}}, "RetrieveMemoryRecords")
        memory.preferences.side_effect = failure
        memory.keep.side_effect = failure
        workflow, model, _ = answering_workflow(memory)

        with self.assertLogs("test-tug", level="WARNING") as logs:
            outcome, invocation, _ = ask(workflow, ACTOR_ID)

        self.assertEqual(outcome, "answered")
        self.assertEqual(question(model)["content"], [{"text": PROMPT}])
        self.assertEqual(len(logs.records), 2)
        self.assertIn("ThrottlingException", logs.output[0])
        summary = invocation.summary(200)
        self.assertEqual((summary["preferences_used"], summary["kept_in_memory"]), (0, False))


class PreferenceMemoryTests(unittest.TestCase):
    """The calls as AgentCore's API describes them, which the stubber checks."""

    def setUp(self) -> None:
        client = boto3.client(
            "bedrock-agentcore",
            region_name="eu-north-1",
            aws_access_key_id="fixture",
            aws_secret_access_key="fixture",
        )
        self.agentcore = Stubber(client)
        self.agentcore.activate()
        self.memory = PreferenceMemory(client, MEMORY_ID)

    def tearDown(self) -> None:
        self.agentcore.assert_no_pending_responses()

    def test_reads_the_preferences_of_the_user_only(self) -> None:
        def record(text: str) -> dict[str, Any]:
            return {
                "memoryRecordId": "mem-" + "a" * 40,
                "content": {"text": text},
                "memoryStrategyId": "preferences-a1B2c3D4e5",
                "namespaces": [f"/preferences/{ACTOR_ID}"],
                "createdAt": "2026-12-22T12:00:00Z",
            }

        self.agentcore.add_response(
            "retrieve_memory_records",
            {
                "memoryRecordSummaries": [
                    record(PREFERENCE),
                    record("x" * (MAX_PREFERENCE_CHARS + 1)),
                    record(" "),
                ]
            },
            {
                "memoryId": MEMORY_ID,
                "namespace": f"/preferences/{ACTOR_ID}",
                "searchCriteria": {"searchQuery": PROMPT, "topK": MAX_PREFERENCES},
                "maxResults": MAX_PREFERENCES,
            },
        )

        preferences = self.memory.preferences(ACTOR_ID, PROMPT)

        self.assertEqual(preferences, [PREFERENCE])

    def test_keeps_the_question_and_the_answer_as_one_event(self) -> None:
        self.agentcore.add_response(
            "create_event",
            {
                "event": {
                    "memoryId": MEMORY_ID,
                    "actorId": ACTOR_ID,
                    "sessionId": ACTOR_ID,
                    "eventId": "0000001766404800000#a1b2c3d4",
                    "eventTimestamp": "2026-12-22T12:00:00Z",
                    "payload": [],
                }
            },
            {
                "memoryId": MEMORY_ID,
                "actorId": ACTOR_ID,
                "sessionId": ACTOR_ID,
                "eventTimestamp": ANY,
                "payload": [
                    {"conversational": {"role": "USER", "content": {"text": PROMPT}}},
                    {"conversational": {"role": "ASSISTANT", "content": {"text": ANSWER}}},
                ],
            },
        )

        self.memory.keep(ACTOR_ID, PROMPT, ANSWER)
