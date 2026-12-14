import json
import os
import tempfile
import unittest
from typing import Any
from unittest.mock import Mock, patch

from botocore.config import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from fixtures import published_glue
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from tug.app import create_app
from tug.model_context.catalog import CatalogError, load_catalog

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
            "TUG_BEDROCK_MODELS": '{"fixture": {"model_id": "fixture-model"}}',
            "TUG_DEFAULT_MODEL": "fixture",
            "TUG_ATHENA_WORKGROUP": "fixture",
            "TUG_PROMPT_INJECTION_THRESHOLD": threshold,
            **environment,
        }
        with (
            patch.dict(os.environ, settings),
            patch("tug.app.boto3.client", side_effect=sdk_client),
        ):
            return create_app().test_client()

    def invoke(self, client: FlaskClient) -> tuple[TestResponse, dict[str, Any]]:
        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = client.post("/invocations", json={"prompt": PROMPT})
        log = logs.records[0].getMessage()
        self.assertNotIn(PROMPT, log)
        return response, json.loads(log)

    def test_allowed_prompt_is_screened_once_before_the_workflow(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        response, log = self.invoke(self.client(threshold="0.8", TUG_MAX_QUERY_ATTEMPTS="11"))

        self.assertEqual(response.status_code, 200)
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
        self.assertIn(
            "up to 11 SQL attempts", self.aws.model.converse.call_args.kwargs["system"][0]["text"]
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
        missing = catalog.dataset("index-daily-change-regular-hours").name
        self.aws.glue = published_glue(catalog, **{missing: None})
        response, log = self.invoke(self.client())

        self.assertEqual(response.status_code, 503)
        self.assertIn(
            f"Glue has no table {catalog.database}.{missing}.", response.get_json()["error"]
        )
        self.assertEqual(log["outcome"], "catalog_mismatch")
        self.aws.model.converse.assert_not_called()

    def test_score_at_threshold_blocks_before_glue_nova_or_athena(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        response, log = self.invoke(self.client())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "answer": "I couldn't process that prompt. Try rephrasing it as a market-data question.",
                "query_ids": [],
            },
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
                response, log = self.invoke(client)

                self.assertEqual(response.status_code, 503)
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
        self.assertEqual(self.aws.mock_calls, [])

    def test_selects_an_approved_model_for_each_request(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        client = self.client(
            TUG_BEDROCK_MODELS=json.dumps(
                {
                    "fixture": {"model_id": "fixture-model", "temperature": 0},
                    "sonnet": {"model_id": "fixture-sonnet", "max_tokens": 8192},
                    "gpt": {"model_id": "fixture-gpt", "max_tokens": 4096},
                }
            )
        )

        for alias, expected_model, options in (
            ("sonnet", "fixture-sonnet", {"maxTokens": 8192}),
            ("gpt", "fixture-gpt", {"maxTokens": 4096}),
            (None, "fixture-model", {"maxTokens": 1600, "temperature": 0}),
        ):
            with (
                self.subTest(alias=alias),
                self.assertLogs("tug.invocations", level="INFO") as logs,
            ):
                payload = {"prompt": PROMPT}
                if alias is not None:
                    payload["model"] = alias
                response = client.post("/invocations", json=payload)

                self.assertEqual(response.status_code, 200)
                request = self.aws.model.converse.call_args.kwargs
                self.assertEqual(request["modelId"], expected_model)
                self.assertEqual(request["inferenceConfig"], options)
                self.assertEqual(
                    json.loads(logs.records[0].getMessage())["model_id"], expected_model
                )

    def test_rejects_an_unapproved_model_before_calling_aws(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            response = self.client().post(
                "/invocations", json={"prompt": PROMPT, "model": "fixture-model"}
            )
        self.assertEqual(response.get_json(), {"code": "unsupported_model"})
        self.assertEqual(self.aws.mock_calls, [])

    def test_reports_a_model_access_error_without_falling_back(self) -> None:
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0)
        self.aws.model.converse.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException"}}, "Converse"
        )
        with self.assertLogs("tug.invocations", level="INFO"):
            response = self.client(
                TUG_BEDROCK_MODELS='{"sonnet":{"model_id":"fixture-sonnet"}}',
                TUG_DEFAULT_MODEL="sonnet",
            ).post(
                "/invocations",
                json={"prompt": PROMPT, "model": "sonnet"},
            )
        self.assertEqual(response.get_json(), {"code": "model_unavailable"})
        self.aws.model.converse.assert_called_once()
        self.assertEqual(self.aws.model.converse.call_args.kwargs["modelId"], "fixture-sonnet")
