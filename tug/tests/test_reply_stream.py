import unittest
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

from botocore.exceptions import ClientError
from fixtures import check_fits, protocol_file, reply_stream_events
from flask import Flask
from werkzeug.test import TestResponse

from tug.aws.bedrock import BedrockModel, ModelUnavailable
from tug.aws.guardrails import GuardrailUnavailable
from tug.deadline import AnswerWorkers
from tug.http.api import register_routes
from tug.invocation import Invocation
from tug.model_context.publication import CatalogMismatch

REPLY_STREAM = protocol_file("reply-stream.v1.schema.json")
EQUITY_RESEARCH_AGENT_API = protocol_file("equity-research-agent-api.v1.json")
(PATH,) = EQUITY_RESEARCH_AGENT_API["paths"]
QUESTION = EQUITY_RESEARCH_AGENT_API["components"]["schemas"]["Question"]["examples"][0]
REFUSAL = f"equity-research-agent-api.v1.json#/paths/{PATH.replace('/', '~1')}/post/responses/400/content/application~1json/schema"


def example(event: str, fields: set[str]) -> tuple[str, Any]:
    """The protocol's example of this event with exactly these fields."""
    return next(
        (e["event"], e["data"])
        for e in REPLY_STREAM["examples"]
        if e["event"] == event and set(e["data"]) == fields
    )


PROGRESS = example("progress", {"message"})
DELTA = example("delta", {"text"})
DONE = example("done", set())


def post(answer: Callable[..., Any], **question: Any) -> TestResponse:
    app = Flask("test-tug-reply-stream")
    app.logger.disabled = True
    model = BedrockModel("fixture")
    register_routes(
        app,
        answer=answer,
        answer_workers=AnswerWorkers(max_workers=1),
        models={"default": model, QUESTION["model"]: model},
        question_helper=Mock(),
    )
    return app.test_client().post(PATH, json={"prompt": "Question", **question})


def answer_like_the_examples(
    prompt: str, deadline: float, invocation: Invocation, *, model: object
) -> Any:
    invocation.report_progress(PROGRESS[1]["message"])
    return "answered", {"answer": DELTA[1]["text"], "query_ids": []}


def failing_with(failure: Exception) -> Callable[..., Any]:
    def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
        raise failure

    return answer


class ReplyStreamTests(unittest.TestCase):
    def test_answers_the_example_question_with_the_example_events(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            events = reply_stream_events(post(answer_like_the_examples, **QUESTION))
        self.assertEqual(events, [PROGRESS, DELTA, DONE])

    def test_every_failure_ends_the_answer_with_an_error_of_the_protocol(self) -> None:
        answers = [
            *map(
                failing_with,
                (
                    ModelUnavailable("AccessDeniedException"),
                    GuardrailUnavailable("ThrottlingException"),
                    CatalogMismatch("Glue has no table markets.bars."),
                    ClientError({"Error": {"Code": "ThrottlingException"}}, "StartQueryExecution"),
                    RuntimeError("crash"),
                ),
            )
        ]
        with self.assertLogs("tug.invocations", level="INFO"):
            last_events = [reply_stream_events(post(answer))[-1] for answer in answers]
            last_events.append(
                reply_stream_events(post(answer_like_the_examples, model="unknown"))[-1]
            )
        self.assertEqual([name for name, _ in last_events], ["error"] * len(last_events))

    def test_refuses_an_unreadable_prompt_as_the_api_describes(self) -> None:
        with self.assertLogs("tug.invocations", level="INFO"):
            response = post(answer_like_the_examples, prompt=" ")
        self.assertEqual(response.status_code, 400)
        check_fits(REFUSAL, response.get_json())
        self.assertEqual(response.get_json()["code"], "invalid_prompt")


if __name__ == "__main__":
    unittest.main()
