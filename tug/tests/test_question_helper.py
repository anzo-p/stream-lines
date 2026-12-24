import json
import os
import unittest
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock, patch

from botocore.config import Config
from fixtures import check_fits, protocol_file, published_glue
from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from tug.app import create_app
from tug.aws.bedrock import BedrockModel, ModelUnavailable
from tug.aws.guardrails import GuardrailUnavailable
from tug.conversation import CONVERSATION
from tug.http.api import register_routes
from tug.invocation import Invocation
from tug.model_context.catalog import load_catalog
from tug.models import bedrock_models, question_helper_model
from tug.question_helper import (
    BLOCKED,
    MAX_SUGGESTIONS,
    ONLY_THE_JSON,
    RULES,
    WORK_IT_OUT,
    WRITE_QUESTIONS,
    read_suggestions,
)
from tug.work import AnswerWorkers

API = "equity-research-agent-api.v1.json#/components"
SCHEMAS = protocol_file("equity-research-agent-api.v1.json")["components"]["schemas"]
DRAFT = SCHEMAS["QuestionDraft"]["examples"][0]
SUGGESTIONS = SCHEMAS["QuestionSuggestions"]["examples"]
ERROR = "reply-stream.v1.schema.json#/$defs/error"
ANALYSIS = "Apple's closing prices are in the daily prices table, over the last year."


def suggesting(outcome: str, suggestions: Any) -> Callable[..., Any]:
    def suggest(draft: str, invocation: Invocation) -> Any:
        return outcome, suggestions

    return suggest


def failing_with(failure: Exception) -> Callable[..., Any]:
    def suggest(draft: str, invocation: Invocation) -> Any:
        raise failure

    return suggest


def post(suggest: Callable[..., Any], payload: dict[str, Any]) -> TestResponse:
    app = Flask("test-tug-question-helper")
    app.logger.disabled = True
    helper = Mock(model=BedrockModel("fixture"), suggest=suggest)
    register_routes(
        app,
        answer=Mock(),
        answer_workers=AnswerWorkers(max_workers=1),
        models={"default": BedrockModel("fixture")},
        question_helper=helper,
    )
    return app.test_client().post("/invocations", json=payload)


class ReadSuggestionsTests(unittest.TestCase):
    def test_reads_the_object_around_other_text(self) -> None:
        text = 'Here you go:\n{"questions": [" A? ", "B?"], "note": " No dividends. "}\nDone.'
        self.assertEqual(
            read_suggestions(text), {"questions": ["A?", "B?"], "note": "No dividends."}
        )

    def test_keeps_distinct_questions_up_to_the_most_wanted(self) -> None:
        questions = ["A?", "A?", "", 7, *[f"Q{n}?" for n in range(MAX_SUGGESTIONS + 2)]]
        suggestions = read_suggestions(json.dumps({"questions": questions}))
        assert suggestions is not None
        self.assertEqual(suggestions["questions"][:2], ["A?", "Q0?"])
        self.assertEqual(len(suggestions["questions"]), MAX_SUGGESTIONS)
        self.assertNotIn("note", suggestions)

    def test_a_note_alone_is_enough(self) -> None:
        self.assertEqual(
            read_suggestions('{"questions": [], "note": "There is no data on bonds."}'),
            {"questions": [], "note": "There is no data on bonds."},
        )

    def test_reads_nothing_from_a_reply_without_suggestions(self) -> None:
        for text in ("", "No JSON here", '{"questions": "A?"}', '{"questions": []}', "{oops}"):
            with self.subTest(text=text):
                self.assertIsNone(read_suggestions(text))

    def test_what_it_reads_fits_the_protocol(self) -> None:
        for example in SUGGESTIONS:
            self.assertEqual(read_suggestions(json.dumps(example)), example)
            check_fits(f"{API}/schemas/QuestionSuggestions", example)


class QuestionHelperRouteTests(unittest.TestCase):
    def test_the_example_draft_gets_the_example_suggestions(self) -> None:
        check_fits(f"{API}/schemas/QuestionDraft", DRAFT)
        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = post(suggesting("suggested", SUGGESTIONS[0]), DRAFT)
        self.assertEqual((response.status_code, response.mimetype), (200, "application/json"))
        self.assertEqual(response.get_json(), SUGGESTIONS[0])
        log = json.loads(logs.records[0].getMessage())
        self.assertEqual((log["outcome"], log["model_id"]), ("suggested", "fixture"))
        self.assertNotIn(DRAFT["draft"], logs.records[0].getMessage())

    def test_refuses_an_unreadable_draft_as_the_api_describes(self) -> None:
        for payload in (
            {"draft": " "},
            {"draft": "x" * (CONVERSATION["maxPromptChars"] + 1)},
            {"draft": "Apple?", "model": "nova"},
            {"draft": "Apple?", "prompt": "Apple?"},
            {"draft": "Apple?", "turns": []},
        ):
            with self.subTest(payload=payload), self.assertLogs("tug.invocations", level="INFO"):
                response = post(suggesting("suggested", SUGGESTIONS[0]), payload)
                self.assertEqual(response.status_code, 400)
                check_fits(ERROR, response.get_json())
                self.assertEqual(response.get_json()["code"], "invalid_prompt")

    def test_every_failure_is_an_error_of_the_protocol(self) -> None:
        failures = {
            "model_unavailable": (failing_with(ModelUnavailable("AccessDeniedException")), 503),
            "guardrail_unavailable": (failing_with(GuardrailUnavailable("Throttling")), 503),
            "unreadable_suggestions": (suggesting("unreadable_suggestions", None), 502),
        }
        for code, (suggest, status) in failures.items():
            with self.subTest(code=code), self.assertLogs("tug.invocations", level="INFO") as logs:
                response = post(suggest, DRAFT)
                self.assertEqual(response.status_code, status)
                check_fits(ERROR, response.get_json())
                self.assertEqual(response.get_json()["code"], code)
                self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], code)


class QuestionHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.aws = Mock()
        self.aws.glue = published_glue(load_catalog())
        self.aws.screening.invoke_guardrail_checks.return_value = {
            "results": {
                "promptAttack": {"results": [{"category": "PROMPT_INJECTION", "severityScore": 0}]}
            }
        }
        self.model_replies(ANALYSIS, json.dumps(SUGGESTIONS[1]))

    def model_replies(self, *texts: str) -> None:
        self.aws.model.converse.side_effect = [
            {
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": text}]}},
                "usage": {"inputTokens": 5000, "outputTokens": 60},
            }
            for text in texts
        ]

    def client(self) -> FlaskClient:
        def sdk_client(service: str, *, region_name: str, config: Config) -> Mock:
            if service == "bedrock-runtime":
                return self.aws.screening if config.read_timeout == 3 else self.aws.model
            return getattr(self.aws, service)

        settings = {"AWS_REGION": "eu-north-1", "TUG_ATHENA_WORKGROUP": "fixture"}
        with (
            patch.dict(os.environ, settings),
            patch("tug.app.boto3.client", side_effect=sdk_client),
        ):
            return create_app().test_client()

    def suggest(self) -> tuple[TestResponse, dict[str, Any]]:
        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.client().post("/invocations", json=DRAFT)
        return response, json.loads(logs.records[0].getMessage())

    def requests(self) -> list[dict[str, Any]]:
        return [call.kwargs for call in self.aws.model.converse.call_args_list]

    def test_works_the_draft_out_then_writes_the_questions_without_tools(self) -> None:
        response, log = self.suggest()

        self.assertEqual(response.get_json(), SUGGESTIONS[1])
        work_out, write = self.requests()
        self.assertEqual(
            work_out["messages"],
            [{"role": "user", "content": [{"text": DRAFT["draft"]}, {"text": WORK_IT_OUT}]}],
        )
        self.assertEqual(
            write["messages"],
            [
                {"role": "user", "content": [{"text": DRAFT["draft"]}]},
                {"role": "assistant", "content": [{"text": ANALYSIS}]},
                {"role": "user", "content": [{"text": WRITE_QUESTIONS}]},
            ],
        )
        model = question_helper_model(bedrock_models())
        for request in (work_out, write):
            self.assertEqual(request["modelId"], model.model_id)
            self.assertNotIn("toolConfig", request)
            self.assertNotIn("additionalModelRequestFields", request)
            system = request["system"][0]["text"]
            self.assertTrue(system.startswith(RULES))
            self.assertIn("AAPL Apple", system)
            self.assertIn("# Calculated measures", system)
            self.assertIn("- price_to_earnings (P/E", system)
            for table in load_catalog().tables:
                self.assertIn(table.name, system)
            self.assertEqual(request["system"][1:], [{"cachePoint": {"type": "default"}}])
        self.assertEqual((log["outcome"], log["bedrock_calls"]), ("suggested", 2))
        self.assertEqual(log["guardrail_decision"], "allow")

    def test_asks_once_more_for_questions_it_could_not_read(self) -> None:
        self.model_replies(ANALYSIS, "Here they are.", json.dumps(SUGGESTIONS[0]))
        response, log = self.suggest()

        self.assertEqual(response.get_json(), SUGGESTIONS[0])
        self.assertEqual(
            self.requests()[2]["messages"][-2:],
            [
                {"role": "assistant", "content": [{"text": "Here they are."}]},
                {"role": "user", "content": [{"text": ONLY_THE_JSON}]},
            ],
        )
        self.assertEqual((log["outcome"], log["bedrock_calls"]), ("suggested", 3))

    def test_gives_up_after_three_turns(self) -> None:
        self.model_replies(ANALYSIS, "Here they are.", "Still no JSON.")
        response, log = self.suggest()

        self.assertEqual(response.status_code, 502)
        self.assertEqual((log["outcome"], log["bedrock_calls"]), ("unreadable_suggestions", 3))

    def test_a_blocked_draft_gets_a_note_and_no_model_call(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value["results"]["promptAttack"][
            "results"
        ][0]["severityScore"] = 0.9
        response, log = self.suggest()

        self.assertEqual(response.get_json(), {"questions": [], "note": BLOCKED})
        self.aws.model.converse.assert_not_called()
        self.assertEqual(log["outcome"], "prompt_blocked")

    def test_the_helper_model_reasons_only_in_answers(self) -> None:
        reasoning = {"reasoningConfig": {"type": "enabled", "maxReasoningEffort": "medium"}}
        models = {"nova": BedrockModel("nova", reasoning_request_fields=reasoning)}

        helper_model = question_helper_model(models, {"model": "nova"})

        self.assertEqual(helper_model, BedrockModel("nova"))
        self.assertEqual(models["nova"].reasoning_request_fields, reasoning)

    def test_the_helper_model_must_be_in_use(self) -> None:
        with self.assertRaisesRegex(ValueError, "question helper's model gpt"):
            question_helper_model(bedrock_models(), {"model": "gpt"})


if __name__ == "__main__":
    unittest.main()
