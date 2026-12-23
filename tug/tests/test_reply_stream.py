import json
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
from tug.conversation import MAX_CHARS_WITH_PROMPT, MAX_MESSAGES_WITH_PROMPT, MAX_PROMPT_CHARS, Turn
from tug.deadline import AnswerWorkers
from tug.http.api import register_routes
from tug.http.validation import MAX_BODY_BYTES
from tug.invocation import Invocation
from tug.model_context.publication import CatalogMismatch

REPLY_STREAM = protocol_file("reply-stream.v1.schema.json")
EQUITY_RESEARCH_AGENT_API = protocol_file("equity-research-agent-api.v1.json")
(PATH,) = EQUITY_RESEARCH_AGENT_API["paths"]
QUESTION, FOLLOW_UP = EQUITY_RESEARCH_AGENT_API["components"]["schemas"]["Question"]["examples"]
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
    return invoke(answer, {"prompt": "Question", **question})


def invoke(answer: Callable[..., Any], payload: Any) -> TestResponse:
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
    return app.test_client().post(PATH, json=payload)


def answer_like_the_examples(
    prompt: str,
    deadline: float,
    invocation: Invocation,
    *,
    model: object,
    turns: object,
    actor_id: object,
) -> Any:
    invocation.report_progress(PROGRESS[1]["message"])
    return "answered", {"answer": DELTA[1]["text"], "query_ids": []}


def failing_with(failure: Exception) -> Callable[..., Any]:
    def answer(
        prompt: str,
        deadline: float,
        invocation: Invocation,
        *,
        model: object,
        turns: object,
        actor_id: object,
    ) -> Any:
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

    def test_answers_with_the_turns_before_the_prompt_as_the_user(self) -> None:
        received = []

        def answer(prompt: str, deadline: float, invocation: Invocation, **options: Any) -> Any:
            received.append((options["turns"], options["actor_id"]))
            return answer_like_the_examples(prompt, deadline, invocation, **options)

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            events = [reply_stream_events(post(answer, **asked)) for asked in (FOLLOW_UP, QUESTION)]
        self.assertEqual(events, [[PROGRESS, DELTA, DONE]] * 2)
        turns = [Turn(**turn) for turn in FOLLOW_UP["turns"]]
        self.assertEqual(received, [(turns, FOLLOW_UP["actorId"]), ([], None)])
        self.assertNotIn(FOLLOW_UP["actorId"], " ".join(logs.output))

    def test_takes_an_actor_id_only_in_the_shape_that_brook_makes(self) -> None:
        brooks = FOLLOW_UP["actorId"]
        for actor_id in (brooks.upper(), brooks[:-1], brooks + "0", "", 1, None):
            with self.subTest(actor_id=actor_id), self.assertLogs("tug.invocations", level="INFO"):
                response = post(answer_like_the_examples, actorId=actor_id)
                self.assertEqual(response.status_code, 400)
                check_fits(REFUSAL, response.get_json())
                self.assertEqual(response.get_json()["code"], "invalid_prompt")

    def test_takes_a_question_id_only_as_a_uuid(self) -> None:
        question_id = FOLLOW_UP["questionId"]
        unreadable = (question_id.replace("-", ""), question_id[:-1], "", 1, None)
        payloads = [
            *({"prompt": "Question", "questionId": unreadable_id} for unreadable_id in unreadable),
            *({"stop": unreadable_id} for unreadable_id in unreadable),
            {"stop": question_id, "prompt": "Question"},
        ]
        for payload in payloads:
            with self.subTest(payload=payload), self.assertLogs("tug.invocations", level="INFO"):
                response = invoke(answer_like_the_examples, payload)
                self.assertEqual(response.status_code, 400)
                check_fits(REFUSAL, response.get_json())
                self.assertEqual(response.get_json()["code"], "invalid_prompt")

    def test_takes_as_many_turns_as_the_limits_allow_and_no_more(self) -> None:
        question = {"role": "user", "content": "q"}
        answer = {"role": "assistant", "content": "a"}
        most_pairs = (MAX_MESSAGES_WITH_PROMPT - 1) // 2
        answer_to_fill = {
            "role": "assistant",
            "content": "a" * (MAX_CHARS_WITH_PROMPT - 1 - len("Question")),
        }
        for turns, status in (
            ([], 200),
            ([question, answer] * most_pairs, 200),
            ([question, answer_to_fill], 200),
            ([question, answer] * (most_pairs + 1), 400),
            ([question, {**answer_to_fill, "content": answer_to_fill["content"] + "a"}], 400),
            ([{**question, "content": "q" * (MAX_PROMPT_CHARS + 1)}, answer], 400),
            ("q", 400),
            ([question], 400),
            ([answer, question], 400),
            ([question, question], 400),
            ([question, {"role": "system", "content": "a"}], 400),
            ([question, {"role": "assistant", "content": " "}], 400),
            ([question, {**answer, "extra": 1}], 400),
        ):
            with self.subTest(turns=turns), self.assertLogs("tug.invocations", level="INFO"):
                response = post(answer_like_the_examples, turns=turns)
                if status == 200:
                    self.assertEqual(reply_stream_events(response), [PROGRESS, DELTA, DONE])
                else:
                    self.assertEqual(response.status_code, status)
                    check_fits(REFUSAL, response.get_json())
                    self.assertEqual(response.get_json()["code"], "invalid_prompt")

    def test_the_longest_question_fits_in_one_request(self) -> None:
        turn_count = 2 * ((MAX_MESSAGES_WITH_PROMPT - 1) // 2)
        # Escaped in JSON as \uXXXX\uXXXX, the most bytes that one character can take.
        text = "\U0001f600" * (MAX_CHARS_WITH_PROMPT // (turn_count + 1))
        roles = ("user", "assistant") * (turn_count // 2)
        turns = [{"role": role, "content": text} for role in roles]
        body = json.dumps(
            {"prompt": text, "model": "nova", "actorId": FOLLOW_UP["actorId"], "turns": turns}
        )
        self.assertLessEqual(len(body), MAX_BODY_BYTES)

        app = Flask("test-tug-longest-question")
        model = BedrockModel("fixture")
        register_routes(
            app,
            answer=answer_like_the_examples,
            answer_workers=AnswerWorkers(max_workers=1),
            models={"default": model, "nova": model},
            question_helper=Mock(),
        )
        with self.assertLogs("tug.invocations", level="INFO"):
            response = app.test_client().post(PATH, data=body, content_type="application/json")
            self.assertEqual(reply_stream_events(response), [PROGRESS, DELTA, DONE])


if __name__ == "__main__":
    unittest.main()
