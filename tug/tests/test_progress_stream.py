import json
import logging
import unittest
from collections.abc import Callable
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock, patch

from fixtures import check_fits, protocol_file, reply_stream_events, server_sent_events
from flask import Flask
from werkzeug.test import TestResponse

from tug.aws.bedrock import BedrockModel, ModelBusy, ModelUnavailable
from tug.deadline import AnswerWorkers, RequestStopped
from tug.http.api import register_routes
from tug.invocation import Invocation

REPLY = {"answer": "40 bars.", "query_ids": ["query-1"]}
ANSWERED = [("delta", {"text": "40 bars."}), ("done", {})]
TUG_API = "equity-research-agent-api.v1.json"
(STOP,) = protocol_file(TUG_API)["components"]["schemas"]["AnswerStop"]["examples"]
OTHER_QUESTION_ID = "0b9f6a52-7c1e-4d38-8a44-5e2f9d1c7b10"


class ProgressStreamTests(unittest.TestCase):
    def post(self, answer: Callable[..., Any], **payload: Any) -> TestResponse:
        app = Flask("test-tug-stream")
        register_routes(
            app,
            answer=answer,
            answer_workers=AnswerWorkers(max_workers=1),
            models={"default": BedrockModel("fixture")},
            question_helper=Mock(),
        )
        return app.test_client().post("/invocations", json={"prompt": "Question", **payload})

    def test_sends_an_update_while_the_answer_is_still_being_worked_on(self) -> None:
        update_received = Event()

        def answer(
            prompt: str,
            deadline: float,
            invocation: Invocation,
            *,
            model: object,
            turns: object,
            actor_id: object,
        ) -> Any:
            invocation.report_progress("Running query 1")
            if not update_received.wait(timeout=5):
                raise AssertionError("The update was held back until the answer was ready.")
            return "answered", REPLY

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.post(answer)
            received = []
            for chunk in response.response:
                received.append(chunk)
                update_received.set()

        self.assertEqual(response.mimetype, "text/event-stream")
        self.assertEqual(
            server_sent_events(b"".join(map(_as_bytes, received)).decode()),
            [("progress", {"message": "Running query 1"}), *ANSWERED],
        )
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "answered")

    def test_ping_says_busy_while_an_answer_is_being_worked_on(self) -> None:
        app = Flask("test-tug-stream")
        workers = AnswerWorkers(max_workers=1)
        register_routes(
            app, answer=Mock(), answer_workers=workers, models={}, question_helper=Mock()
        )
        release = Event()

        def status() -> Any:
            return app.test_client().get("/ping").get_json()["status"]

        self.assertEqual(status(), "Healthy")
        running = workers.start(
            lambda *_: release.wait(timeout=5), "Question", monotonic() + 5, Invocation()
        )
        self.assertEqual(status(), "HealthyBusy")
        release.set()
        list(running.progress())
        self.assertEqual(status(), "Healthy")

    def test_a_late_failure_is_the_last_message(self) -> None:
        for error, code in (
            (ModelUnavailable("AccessDeniedException"), "model_unavailable"),
            (RuntimeError("secret detail"), "equity_research_failed"),
        ):

            def answer(
                prompt: str,
                deadline: float,
                invocation: Invocation,
                *,
                model: object,
                turns: object,
                actor_id: object,
                failure: Exception = error,
            ) -> Any:
                invocation.report_progress("Asking the model")
                raise failure

            with (
                self.subTest(error),
                self.assertLogs("test-tug-stream", level=logging.WARNING),
                self.assertLogs("tug.invocations", level="INFO"),
            ):
                received = reply_stream_events(self.post(answer))
                self.assertEqual(len(received), 2)
                self.assertEqual(received[0], ("progress", {"message": "Asking the model"}))
                self.assertEqual((received[1][0], received[1][1]["code"]), ("error", code))
                self.assertNotIn("secret detail", json.dumps(received))

    def test_a_busy_model_is_unavailable_to_the_caller_and_busy_in_the_log(self) -> None:
        def answer(prompt: str, deadline: float, invocation: Invocation, **_: object) -> Any:
            raise ModelBusy("ThrottlingException: Too many tokens")

        with (
            self.assertLogs("test-tug-stream", level=logging.WARNING) as warnings,
            self.assertLogs("tug.invocations", level="INFO") as logs,
        ):
            received = reply_stream_events(self.post(answer))

        self.assertEqual((received[-1][0], received[-1][1]["code"]), ("error", "model_unavailable"))
        self.assertIn("busy", received[-1][1]["message"])
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "model_busy")
        self.assertIn("Too many tokens", " ".join(warnings.output))

    def test_a_caller_that_leaves_stops_the_work(self) -> None:
        work_stopped = Event()

        def answer(
            prompt: str,
            deadline: float,
            invocation: Invocation,
            *,
            model: object,
            turns: object,
            actor_id: object,
        ) -> Any:
            invocation.report_progress("Running query 1")
            started = monotonic()
            while monotonic() - started < 5 and not invocation.stopped:
                sleep(0.01)
            if invocation.stopped:
                work_stopped.set()
            return "answered", REPLY

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.post(answer)
            next(iter(response.response))
            response.close()

        self.assertTrue(work_stopped.wait(timeout=5))
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "client_disconnected")

    def test_a_stop_with_the_question_id_ends_its_answer_as_stopped(self) -> None:
        def answer(prompt: str, deadline: float, invocation: Invocation, **_: object) -> Any:
            invocation.report_progress("Running query 1")
            started = monotonic()
            while monotonic() - started < 5 and not invocation.stopped:
                sleep(0.01)
            if invocation.stopped:
                raise RequestStopped
            return "answered", REPLY

        app = Flask("test-tug-stream")
        register_routes(
            app,
            answer=answer,
            answer_workers=AnswerWorkers(max_workers=1),
            models={"default": BedrockModel("fixture")},
            question_helper=Mock(),
        )
        tug = app.test_client()

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = tug.post(
                "/invocations", json={"prompt": "Question", "questionId": STOP["stop"]}
            )
            chunks = response.iter_encoded()
            received = [next(chunks)]
            stops = [
                tug.post("/invocations", json={"stop": OTHER_QUESTION_ID}),
                tug.post("/invocations", json=STOP),
            ]
            received.extend(chunks)
            stops.append(tug.post("/invocations", json=STOP))

        events = server_sent_events(b"".join(received).decode())
        for name, data in events:
            check_fits("reply-stream.v1.schema.json", {"event": name, "data": data})
        self.assertEqual(events[0], ("progress", {"message": "Running query 1"}))
        self.assertEqual((events[-1][0], events[-1][1]["code"]), ("error", "stopped"))
        for stop in stops:
            check_fits(f"{TUG_API}#/components/schemas/AnswerStopResult", stop.get_json())
        self.assertEqual([stop.get_json()["stopped"] for stop in stops], [False, True, False])
        outcomes = sorted(json.loads(record.getMessage())["outcome"] for record in logs.records)
        self.assertEqual(
            outcomes, ["nothing_to_stop", "nothing_to_stop", "stopped", "stopped_an_answer"]
        )

    def test_a_stream_ends_at_the_deadline(self) -> None:
        release = Event()

        stopped_by_the_deadline = Event()

        def answer(
            prompt: str,
            deadline: float,
            invocation: Invocation,
            *,
            model: object,
            turns: object,
            actor_id: object,
        ) -> Any:
            invocation.report_progress("Running query 1")
            release.wait(timeout=5)
            if invocation.stopped:
                stopped_by_the_deadline.set()
            return "answered", REPLY

        with (
            patch("tug.http.api.REQUEST_TIMEOUT", 0.2),
            self.assertLogs("tug.invocations", level="INFO") as logs,
        ):
            received = reply_stream_events(self.post(answer))
        release.set()

        self.assertIn("timed out", received[-2][1]["text"])
        self.assertEqual(received[-1], ("done", {}))
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "timeout")
        self.assertTrue(stopped_by_the_deadline.wait(timeout=5))


def _as_bytes(chunk: str | bytes) -> bytes:
    return chunk.encode() if isinstance(chunk, str) else chunk


if __name__ == "__main__":
    unittest.main()
