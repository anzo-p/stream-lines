import json
import logging
import unittest
from collections.abc import Callable
from threading import Event
from time import monotonic, sleep
from typing import Any
from unittest.mock import Mock, patch

from fixtures import server_sent_events
from flask import Flask
from werkzeug.test import TestResponse

from tug.aws.bedrock import BedrockModel, ModelUnavailable
from tug.deadline import AnswerWorkers
from tug.http.api import register_routes
from tug.invocation import Invocation

REPLY = {"answer": "40 bars.", "query_ids": ["query-1"]}
ANSWERED = [("delta", {"text": "40 bars."}), ("done", {"query_ids": ["query-1"]})]


def events(response: TestResponse) -> list[tuple[str, Any]]:
    return server_sent_events(response.get_data(as_text=True))


class ProgressStreamTests(unittest.TestCase):
    def post(self, answer: Callable[..., Any], **payload: Any) -> TestResponse:
        app = Flask("test-tug-stream")
        register_routes(
            app,
            answer=answer,
            answer_workers=AnswerWorkers(max_workers=1),
            models={"default": BedrockModel("fixture")},
        )
        return app.test_client().post("/invocations", json={"prompt": "Question", **payload})

    def test_sends_an_update_while_the_answer_is_still_being_worked_on(self) -> None:
        update_received = Event()

        def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
            invocation.report_progress("Running query 1")
            if not update_received.wait(timeout=5):
                raise AssertionError("The update was held back until the answer was ready.")
            return "answered", REPLY

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.post(answer, stream=True)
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
        register_routes(app, answer=Mock(), answer_workers=workers, models={})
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

    def test_replies_without_updates_unless_asked_to_stream(self) -> None:
        def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
            invocation.report_progress("Running query 1")
            return "answered", REPLY

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.post(answer)

        self.assertEqual(response.get_json(), {"text": "40 bars.", "query_ids": ["query-1"]})
        self.assertEqual(len(logs.records), 1)

    def test_a_late_failure_is_the_last_message(self) -> None:
        for error, code in (
            (ModelUnavailable("AccessDeniedException"), "model_unavailable"),
            (RuntimeError("secret detail"), "tug_failed"),
        ):

            def answer(
                prompt: str,
                deadline: float,
                invocation: Invocation,
                *,
                model: object,
                failure: Exception = error,
            ) -> Any:
                invocation.report_progress("Asking the model")
                raise failure

            with (
                self.subTest(error),
                self.assertLogs("test-tug-stream", level=logging.WARNING),
                self.assertLogs("tug.invocations", level="INFO"),
            ):
                received = events(self.post(answer, stream=True))
                self.assertEqual(len(received), 2)
                self.assertEqual(received[0], ("progress", {"message": "Asking the model"}))
                self.assertEqual((received[1][0], received[1][1]["code"]), ("error", code))
                self.assertNotIn("secret detail", json.dumps(received))

    def test_a_caller_that_leaves_stops_the_work(self) -> None:
        work_stopped = Event()

        def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
            invocation.report_progress("Running query 1")
            started = monotonic()
            while monotonic() - started < 5 and not invocation.stopped:
                sleep(0.01)
            if invocation.stopped:
                work_stopped.set()
            return "answered", REPLY

        with self.assertLogs("tug.invocations", level="INFO") as logs:
            response = self.post(answer, stream=True)
            next(iter(response.response))
            response.close()

        self.assertTrue(work_stopped.wait(timeout=5))
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "client_disconnected")

    def test_a_stream_ends_at_the_deadline(self) -> None:
        release = Event()

        stopped_by_the_deadline = Event()

        def answer(prompt: str, deadline: float, invocation: Invocation, *, model: object) -> Any:
            invocation.report_progress("Running query 1")
            release.wait(timeout=5)
            if invocation.stopped:
                stopped_by_the_deadline.set()
            return "answered", REPLY

        with (
            patch("tug.http.api.REQUEST_TIMEOUT", 0.2),
            self.assertLogs("tug.invocations", level="INFO") as logs,
        ):
            received = events(self.post(answer, stream=True))
        release.set()

        self.assertIn("timed out", received[-2][1]["text"])
        self.assertEqual(received[-1], ("done", {"query_ids": []}))
        self.assertEqual(json.loads(logs.records[0].getMessage())["outcome"], "timeout")
        self.assertTrue(stopped_by_the_deadline.wait(timeout=5))


def _as_bytes(chunk: str | bytes) -> bytes:
    return chunk.encode() if isinstance(chunk, str) else chunk


if __name__ == "__main__":
    unittest.main()
