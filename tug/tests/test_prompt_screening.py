import json
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import Mock, patch

from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from fixtures import completion_line, published_glue, reply_stream_events
from flask.testing import FlaskClient

from tug.app import create_app
from tug.invocation import INVOCATION_COMPLETED, MODEL_CALL_COMPLETED
from tug.model_context.catalog import CatalogError, load_catalog
from tug.model_context.instructions import EARLIER_TURNS
from tug.models import bedrock_models

PROMPT = "Summarize what SELECT COUNT(*) does for these market bars."


def screening_response(score: object) -> dict[str, Any]:
    return {
        "results": {
            "promptAttack": {
                "results": [
                    {
                        "category": "PROMPT_INJECTION",
                        "severityScore": score,
                    }
                ]
            }
        }
    }


class PromptScreeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.aws = Mock()
        self.aws.glue = published_glue(load_catalog())
        self.aws.model.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "An answer with no market evidence."}]}},
        }

    def client(self, threshold: str = "0.6", **environment: str) -> FlaskClient:
        def sdk_client(service: str, *, region_name: str, config: Config) -> Mock:
            if service == "bedrock-runtime":
                return self.aws.screening if config.read_timeout == 3 else self.aws.model
            return getattr(self.aws, service)

        settings = {
            "AWS_REGION": "eu-north-1",
            "TUG_ATHENA_WORKGROUP": "fixture",
            "TUG_PROMPT_INJECTION_THRESHOLD": threshold,
            **environment,
        }
        with (
            patch.dict(os.environ, settings),
            patch("tug.app.boto3.client", side_effect=sdk_client),
        ):
            return create_app().test_client()

    def invoke(
        self, client: FlaskClient, **question: Any
    ) -> tuple[list[tuple[str, Any]], dict[str, Any]]:
        with self.assertLogs("tug.invocations", level="INFO") as logs:
            body = {"prompt": PROMPT, **question}
            events = reply_stream_events(client.post("/invocations", json=body))
        self.assertNotIn(PROMPT, " ".join(logs.output))
        return events, completion_line(logs.records)

    def test_allowed_prompt_is_screened_once_before_the_workflow(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        events, log = self.invoke(self.client(threshold="0.8", TUG_MAX_QUERY_ATTEMPTS="11"))

        self.assertEqual(events[-1][0], "done")
        self.aws.screening.invoke_guardrail_checks.assert_called_once_with(
            messages=[{"role": "user", "content": [{"text": PROMPT}]}],
            checks={"promptAttack": {"categories": [{"category": "PROMPT_INJECTION"}]}},
        )
        self.assertEqual(
            [call[0] for call in self.aws.mock_calls],
            [
                "screening.invoke_guardrail_checks",
                *["glue.get_table"] * len(load_catalog().tables),
                "model.converse",
            ],
        )
        self.assertEqual(log["guardrail_decision"], "allow")
        self.assertEqual(log["guardrail_score"], 0.6)
        system = self.aws.model.converse.call_args.kwargs["system"][0]["text"]
        self.assertIn("up to 11 SQL attempts", system)
        self.assertNotIn(EARLIER_TURNS, system)
        self.assertEqual(log["earlier_turns"], 0)

    def test_screens_the_turns_with_the_prompt_and_asks_with_them_before_it(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        client = self.client()
        self.invoke(client)
        first_question = self.aws.model.converse.call_args.kwargs
        self.aws.reset_mock()
        turns = [
            {"role": "user", "content": "How did Apple do in November?"},
            {"role": "assistant", "content": "Apple (AAPL) rose 4.12% in November."},
        ]
        earlier = [{"role": turn["role"], "content": [{"text": turn["content"]}]} for turn in turns]
        events, log = self.invoke(client, turns=turns)

        self.assertEqual(events[-1][0], "done")
        self.aws.screening.invoke_guardrail_checks.assert_called_once_with(
            messages=[*earlier, {"role": "user", "content": [{"text": PROMPT}]}],
            checks={"promptAttack": {"categories": [{"category": "PROMPT_INJECTION"}]}},
        )
        follow_up = self.aws.model.converse.call_args.kwargs
        self.assertEqual(
            follow_up["messages"],
            [*earlier, {"role": "user", "content": [{"text": PROMPT}, {"text": EARLIER_TURNS}]}],
        )
        self.assertEqual(
            follow_up["system"], first_question["system"], "one system prompt for Bedrock to cache"
        )
        self.assertEqual(log["earlier_turns"], 2)
        self.assertNotIn(turns[0]["content"], json.dumps(log))

    def test_logs_each_model_call_before_the_summary_of_the_request(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.1)
        answer = "An answer with no market evidence."
        self.aws.model.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": answer}]}},
            "usage": {"outputTokens": 9, "cacheWriteInputTokens": 120},
        }

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            reply_stream_events(self.client().post("/invocations", json={"prompt": PROMPT}))

        call, summary = (json.loads(record.getMessage()) for record in logs.records)
        self.assertEqual(
            (call["event"], summary["event"]), (MODEL_CALL_COMPLETED, INVOCATION_COMPLETED)
        )
        self.assertEqual(call["request_id"], summary["request_id"])
        self.assertEqual((call["call"], call["tools"], call["text_chars"]), (1, [], len(answer)))
        self.assertEqual(
            (call["bedrock_output_tokens"], call["bedrock_cache_write_tokens"]), (9, 120)
        )

    def test_refuses_to_start_without_a_valid_protocol(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(CatalogError, "datasets.json"),
        ):
            self.client(TUG_PROTOCOL_DIR=directory)

    def test_glue_mismatch_stops_before_the_model(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        catalog = load_catalog()
        missing = catalog.dataset("index-daily-change-regular-hours-cap-weight").name
        self.aws.glue = published_glue(catalog, **{missing: None})
        events, log = self.invoke(self.client())

        name, failure = events[-1]
        self.assertEqual((name, failure["code"]), ("error", "catalog_mismatch"))
        self.assertIn(f"Glue has no table {catalog.database}.{missing}.", failure["message"])
        self.assertEqual(log["outcome"], "catalog_mismatch")
        self.aws.model.converse.assert_not_called()

    def test_score_at_threshold_blocks_before_glue_nova_or_athena(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        events, log = self.invoke(self.client())

        self.assertEqual(
            events,
            [
                ("guidance", {"guidance": "guided"}),
                ("progress", {"message": "Checking the prompt"}),
                (
                    "delta",
                    {
                        "text": "I couldn't process that prompt. "
                        "Try rephrasing it as an equity research question."
                    },
                ),
                ("done", {}),
            ],
        )
        self.assertEqual(
            [call[0] for call in self.aws.mock_calls], ["screening.invoke_guardrail_checks"]
        )
        self.assertEqual(log["outcome"], "prompt_blocked")
        self.assertEqual(log["guardrail_category"], "PROMPT_INJECTION")
        self.assertEqual(log["guardrail_decision"], "block")
        self.assertEqual(log["guardrail_score"], 0.6)
        self.assertGreaterEqual(log["guardrail_ms"], 0)
        self.assertEqual(log["bedrock_calls"], 0)

    def test_unavailable_screening_stops_before_glue_nova_or_athena(self) -> None:
        request = self.aws.screening.invoke_guardrail_checks
        client = self.client()
        cases: tuple[tuple[str, Exception | dict[str, Any]], ...] = (
            (
                "ThrottlingException",
                ClientError({"Error": {"Code": "ThrottlingException"}}, "InvokeGuardrailChecks"),
            ),
            (
                "ReadTimeoutError",
                ReadTimeoutError(endpoint_url="https://bedrock-runtime.eu-north-1.amazonaws.com"),
            ),
            ("InvalidGuardrailResponse", {}),
            ("InvalidGuardrailResponse", screening_response(float("nan"))),
            ("InvalidGuardrailResponse", screening_response(True)),
        )
        for code, result in cases:
            with self.subTest(code=code, result=result):
                self.aws.reset_mock()
                request.side_effect = result if isinstance(result, Exception) else None
                request.return_value = result
                events, log = self.invoke(client)

                self.assertEqual(events[-1][1]["code"], "guardrail_unavailable")
                self.assertEqual(
                    [call[0] for call in self.aws.mock_calls], ["screening.invoke_guardrail_checks"]
                )
                self.assertEqual(log["outcome"], "guardrail_unavailable")
                self.assertEqual(log["guardrail_decision"], "unavailable")
                self.assertEqual(log["guardrail_error_code"], code)

    def test_invalid_prompt_does_not_call_screening(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            response = self.client().post("/invocations", json={"prompt": "  "})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "invalid_prompt")
        self.assertEqual(self.aws.mock_calls, [])

    def test_selects_an_approved_model_for_each_request(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        client = self.client()
        models = bedrock_models()

        for alias in ("nova", "ergo", None):
            model = models[alias or "default"]
            expected_model = model.model_id
            options: dict[str, float] = {"maxTokens": model.max_tokens}
            if model.temperature is not None:
                options["temperature"] = model.temperature
            with (
                self.subTest(alias=alias),
                self.assertLogs("tug.invocations", level="INFO") as logs,
            ):
                payload = {"prompt": PROMPT}
                if alias is not None:
                    payload["model"] = alias
                reply_stream_events(client.post("/invocations", json=payload))

                request = self.aws.model.converse.call_args.kwargs
                self.assertEqual(request["modelId"], expected_model)
                self.assertEqual(request["inferenceConfig"], options)
                self.assertEqual(
                    request.get("additionalModelRequestFields"), model.reasoning_request_fields
                )
                self.assertEqual(completion_line(logs.records)["model_id"], expected_model)

    def test_rejects_an_unapproved_model_before_calling_aws(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            events = reply_stream_events(
                self.client().post(
                    "/invocations", json={"prompt": PROMPT, "model": "fixture-model"}
                )
            )
        self.assertEqual(events, [("error", events[-1][1])])
        self.assertEqual(events[-1][1]["code"], "unsupported_model")
        self.assertEqual(self.aws.mock_calls, [])

    def test_reports_a_model_access_error_without_falling_back(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        self.aws.model.converse.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException"}}, "Converse"
        )
        with self.assertLogs("tug.invocations", level="INFO"):
            events = reply_stream_events(
                self.client().post("/invocations", json={"prompt": PROMPT, "model": "nova"})
            )
        self.assertEqual(events[-1][1]["code"], "model_unavailable")
        self.aws.model.converse.assert_called_once()
        self.assertEqual(
            self.aws.model.converse.call_args.kwargs["modelId"], bedrock_models()["nova"].model_id
        )
