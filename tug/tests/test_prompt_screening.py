import json
import os
import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, ReadTimeoutError

from tug.app import create_app


PROMPT = "Summarize what SELECT COUNT(*) does for these market bars."


def screening_response(score):
    return {"results": {"promptAttack": {"results": [{
        "category": "PROMPT_INJECTION", "severityScore": score,
    }]}}}


class PromptScreeningTests(unittest.TestCase):
    def setUp(self):
        self.aws = Mock()
        self.aws.glue.get_table.return_value = {"Table": {"StorageDescriptor": {"Columns": []}}}
        self.aws.model.converse.return_value = {
            "stopReason": "end_turn",
            "output": {"message": {"content": [{"text": "An answer with no market evidence."}]}},
        }

    def client(self, threshold="0.6"):
        def sdk_client(service, *, region_name, config):
            if service == "bedrock-runtime":
                return self.aws.screening if config.read_timeout == 3 else self.aws.model
            return getattr(self.aws, service)

        settings = {
            "AWS_REGION": "eu-north-1",
            "BEDROCK_MODEL_ID": "fixture-model",
            "TUG_ATHENA_DATABASE": "markets",
            "TUG_ATHENA_TABLE": "bars",
            "TUG_ATHENA_WORKGROUP": "fixture",
            "TUG_PROMPT_INJECTION_THRESHOLD": threshold,
        }
        with patch.dict(os.environ, settings), patch("tug.app.boto3.client", side_effect=sdk_client):
            return create_app().test_client()

    def invoke(self, client):
        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = client.post("/invocations", json={"prompt": PROMPT})
        log = logs.records[0].getMessage()
        self.assertNotIn(PROMPT, log)
        return response, json.loads(log)

    def test_allowed_prompt_is_screened_once_before_the_workflow(self):
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        response, log = self.invoke(self.client(threshold="0.8"))

        self.assertEqual(response.status_code, 200)
        self.aws.screening.invoke_guardrail_checks.assert_called_once_with(
            messages=[{"role": "user", "content": [{"text": PROMPT}]}],
            checks={"promptAttack": {"categories": [{"category": "PROMPT_INJECTION"}]}},
        )
        self.assertEqual([call[0] for call in self.aws.mock_calls], [
            "screening.invoke_guardrail_checks", "glue.get_table", "model.converse",
        ])
        self.assertEqual(log["guardrail_decision"], "allow")
        self.assertEqual(log["guardrail_score"], 0.6)

    def test_score_at_threshold_blocks_before_glue_nova_or_athena(self):
        self.aws.screening.invoke_guardrail_checks.return_value = screening_response(0.6)
        response, log = self.invoke(self.client())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {
            "answer": "I couldn't process that prompt. Try rephrasing it as a market-data question.",
            "query_ids": [],
        })
        self.assertEqual([call[0] for call in self.aws.mock_calls], ["screening.invoke_guardrail_checks"])
        self.assertEqual(log["outcome"], "prompt_blocked")
        self.assertEqual(log["guardrail_category"], "PROMPT_INJECTION")
        self.assertEqual(log["guardrail_decision"], "block")
        self.assertEqual(log["guardrail_score"], 0.6)
        self.assertGreaterEqual(log["guardrail_ms"], 0)
        self.assertEqual(log["bedrock_calls"], 0)

    def test_unavailable_screening_stops_before_glue_nova_or_athena(self):
        request = self.aws.screening.invoke_guardrail_checks
        client = self.client()
        cases = (
            ("ThrottlingException", ClientError({"Error": {"Code": "ThrottlingException"}}, "InvokeGuardrailChecks")),
            ("ReadTimeoutError", ReadTimeoutError(endpoint_url="https://bedrock-runtime.eu-north-1.amazonaws.com")),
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
                self.assertEqual([call[0] for call in self.aws.mock_calls], ["screening.invoke_guardrail_checks"])
                self.assertEqual(log["outcome"], "guardrail_unavailable")
                self.assertEqual(log["guardrail_decision"], "unavailable")
                self.assertEqual(log["guardrail_error_code"], code)

    def test_invalid_prompt_does_not_call_screening(self):
        with self.assertLogs("tug.invocations", level="INFO"):
            response = self.client().post("/invocations", json={"prompt": "  "})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.aws.mock_calls, [])
