"""Tug's replies follow protocol/json-schema/reply-events.v1.schema.json."""

import json
import unittest
from collections.abc import Callable
from typing import Any

from botocore.exceptions import ClientError
from fixtures import server_sent_events
from flask import Flask
from werkzeug.test import TestResponse

from tug.aws.bedrock import BedrockModel, ModelUnavailable
from tug.aws.guardrails import GuardrailUnavailable
from tug.deadline import AnswerWorkers
from tug.http.api import register_routes
from tug.invocation import Invocation
from tug.model_context.catalog import protocol_directory
from tug.model_context.publication import CatalogMismatch

SCHEMA = json.loads(
    (protocol_directory() / "reply-events.v1.schema.json").read_text(encoding="utf-8")
)
ERROR = SCHEMA["$defs"]["error"]


def example(event: str, fields: set[str]) -> dict[str, Any]:
    """The protocol's example of this event with exactly these fields."""
    return next(e for e in SCHEMA["examples"] if e["event"] == event and set(e["data"]) == fields)


PROGRESS = example("progress", {"message"})
DELTA = example("delta", {"text"})
DONE = example("done", {"query_ids"})
REPLY = next(r for r in SCHEMA["$defs"]["reply"]["examples"] if set(r) == {"text", "query_ids"})


def post(answer: Callable[..., Any], **payload: Any) -> TestResponse:
    app = Flask("test-tug-reply-events")
    app.logger.disabled = True
    register_routes(
        app,
        answer=answer,
        answer_workers=AnswerWorkers(max_workers=1),
        models={"default": BedrockModel("fixture")},
    )
    return app.test_client().post("/invocations", json={"prompt": "Question", **payload})


def answer_like_the_examples(
    prompt: str, deadline: float, invocation: Invocation, *, model: object
) -> Any:
    invocation.report_progress(PROGRESS["data"]["message"])
    return "answered", {"answer": DELTA["data"]["text"], "query_ids": DONE["data"]["query_ids"]}


def failing_with(failure: Exception) -> Callable[..., Any]:
    def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
        raise failure

    return answer


class ReplyEventTests(unittest.TestCase):
    def test_streams_the_examples(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            body = post(answer_like_the_examples, stream=True).get_data(as_text=True)
        self.assertEqual(
            [{"event": name, "data": data} for name, data in server_sent_events(body)],
            [PROGRESS, DELTA, DONE],
        )

    def test_replies_with_the_example_when_not_streaming(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            response = post(answer_like_the_examples)
        self.assertEqual(response.get_json(), REPLY)

    def test_every_error_is_an_error_of_the_protocol(self) -> None:
        failures: tuple[Exception, ...] = (
            ModelUnavailable("AccessDeniedException"),
            GuardrailUnavailable("ThrottlingException"),
            CatalogMismatch("Glue has no table markets.bars."),
            ClientError({"Error": {"Code": "ThrottlingException"}}, "StartQueryExecution"),
        )
        with self.assertLogs("tug.invocations", level="INFO"):
            bodies = [
                post(answer_like_the_examples, prompt=" ").get_json(),
                post(answer_like_the_examples, model="unknown").get_json(),
                *(post(failing_with(failure)).get_json() for failure in failures),
            ]
            streamed = [
                server_sent_events(post(answer, stream=True).get_data(as_text=True))[-1]
                for answer in (*map(failing_with, failures), failing_with(RuntimeError("crash")))
            ]
            streamed.append(
                server_sent_events(
                    post(answer_like_the_examples, model="unknown", stream=True).get_data(
                        as_text=True
                    )
                )[-1]
            )

        self.assertEqual([name for name, _ in streamed], ["error"] * len(streamed))
        for body in bodies + [data for _, data in streamed]:
            with self.subTest(body=body):
                self.assertEqual(set(body), set(ERROR["properties"]))
                self.assertRegex(body["code"], ERROR["properties"]["code"]["pattern"])
                self.assertTrue(body["message"])


if __name__ == "__main__":
    unittest.main()
