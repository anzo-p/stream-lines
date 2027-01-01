import json
import logging
import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from fixtures import protocol_file

from evaluation.deployed import (
    PAUSES_WHEN_BUSY_SECONDS,
    ReplyWithSummary,
    Summaries,
    TugReply,
    ask_again_while_busy,
    pin_guidance,
    read_reply,
)
from evaluation.grading import numbers, problems
from tug.aws.live_settings import LiveSettings, live_settings_from_env
from tug.http.api import server_sent
from tug.invocation import INVOCATION_COMPLETED, MODEL_CALL_COMPLETED
from tug.model_context.guidance import Guidance

EXAMPLES = protocol_file("reply-stream.v1.schema.json")["examples"]


def first_example(event: str) -> dict[str, str]:
    return next(example["data"] for example in EXAMPLES if example["event"] == event)


def streamed(*events: str) -> str:
    """The first example of each event, as Tug streams them."""
    return "".join(server_sent(event, first_example(event)) for event in events)


class TugReplyTests(unittest.TestCase):
    def test_reads_the_answer_or_why_there_is_none(self) -> None:
        answer, failure = first_example("delta")["text"], first_example("error")["code"]
        self.assertEqual(read_reply(streamed("progress", "delta", "done")), (answer, None))
        self.assertEqual(read_reply(streamed("progress", "error")), (None, failure))
        self.assertEqual(read_reply(streamed("progress", "delta")), (None, "incomplete"))


class BusyModelTests(unittest.TestCase):
    def test_asks_again_after_a_longer_pause_each_time_the_model_is_busy(self) -> None:
        outcomes = iter(["model_busy", "model_busy", "answered"])
        pauses: list[float] = []

        def ask() -> ReplyWithSummary:
            return TugReply("request", "answer", None), {"outcome": next(outcomes)}

        with redirect_stdout(StringIO()) as printed:
            reply, summary = ask_again_while_busy(ask, "ergo latest-bar", wait=pauses.append)

        self.assertEqual(
            (reply.text, summary), ("answer", {"outcome": "answered", "busy_tries": 2})
        )
        self.assertEqual(len(pauses), 2)
        for pause, longest in zip(pauses, PAUSES_WHEN_BUSY_SECONDS):
            self.assertTrue(longest / 2 <= pause <= longest)
        self.assertIn("ergo latest-bar: the model is busy, asking again in", printed.getvalue())

    def test_gives_up_when_the_model_stays_busy(self) -> None:
        pauses: list[float] = []

        def ask() -> ReplyWithSummary:
            return TugReply("request", None, "model_unavailable"), {"outcome": "model_busy"}

        with redirect_stdout(StringIO()):
            _, summary = ask_again_while_busy(ask, "ergo latest-bar", wait=pauses.append)

        self.assertEqual(summary["busy_tries"], len(PAUSES_WHEN_BUSY_SECONDS))
        self.assertEqual(len(pauses), len(PAUSES_WHEN_BUSY_SECONDS))


class SummariesTests(unittest.TestCase):
    def test_keeps_the_model_calls_of_each_request_with_its_summary(self) -> None:
        summaries = Summaries()
        for event, request_id, call in [
            (MODEL_CALL_COMPLETED, "first", 1),
            (MODEL_CALL_COMPLETED, "second", 1),
            (MODEL_CALL_COMPLETED, "first", 2),
            (INVOCATION_COMPLETED, "first", None),
        ]:
            line = {"event": event, "request_id": request_id, "call": call}
            summaries.emit(logging.makeLogRecord({"msg": json.dumps(line)}))

        self.assertEqual(
            [call["call"] for call in summaries.by_request["first"]["model_calls"]], [1, 2]
        )
        self.assertNotIn("second", summaries.by_request)


class PinnedGuidanceTests(unittest.TestCase):
    def test_pins_the_guidance_and_keeps_the_other_live_settings(self) -> None:
        name = "/stream-lines/tug/live-settings"
        client = Mock()
        client.get_parameter.return_value = {
            "Parameter": {"Value": '{"guidance": "guided", "maxPythonSessions": 7}'}
        }
        environment = {"TUG_LIVE_SETTINGS_PARAMETER": name}
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("evaluation.deployed.boto3.client", return_value=client),
        ):
            pin_guidance(Guidance.EXPLORATORY)

            self.assertNotIn("TUG_LIVE_SETTINGS_PARAMETER", os.environ)
            self.assertEqual(
                live_settings_from_env(),
                LiveSettings(guidance=Guidance.EXPLORATORY, max_python_sessions=7),
            )
        client.get_parameter.assert_called_once_with(Name=name)

    def test_pins_the_guidance_over_the_defaults_without_a_parameter(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("evaluation.deployed.boto3.client") as client,
        ):
            pin_guidance(Guidance.EXPLORATORY)

            self.assertEqual(live_settings_from_env(), LiveSettings(guidance=Guidance.EXPLORATORY))
        client.assert_not_called()


class GradingTests(unittest.TestCase):
    def test_reads_numbers_as_people_write_them(self) -> None:
        text = "$1,234.50, -3.2%, −4%, -$5.10, $-6, +7.25% and 8."
        self.assertEqual(numbers(text), [1234.5, -3.2, -4, -5.1, -6, 7.25, 8])

    def test_accepts_rounded_and_full_precision(self) -> None:
        for answer in ("It closed at **$184.23**.", "184.2349", "184.235"):
            with self.subTest(answer):
                self.assertEqual(problems(answer, [(184.2349,)]), [])

    def test_rejects_a_wrong_number_or_sign(self) -> None:
        self.assertEqual(problems("184.25", [(184.2349,)]), ["missing 184.23"])
        self.assertEqual(problems("3.20%", [(-3.2,)]), ["missing -3.20"])

    def test_rankings_need_every_ticker_in_order(self) -> None:
        expected = [("NVDA", 9.5), ("A", 7.25)]
        self.assertEqual(problems("1. NVDA 9.50%\n2. A 7.25%", expected), [])
        self.assertEqual(problems("1. A 7.25%\n2. NVDA 9.50%", expected), ["wrong order"])
        self.assertEqual(problems("NVDA 9.50%, AA 7.25%", expected), ["missing A"])

    def test_missing_data_must_be_said(self) -> None:
        self.assertEqual(problems("The market was closed that day.", None), [])
        self.assertEqual(problems("It wasn’t traded.", None), [])
        self.assertTrue(problems("AAPL closed at $270.10.", None))


if __name__ == "__main__":
    unittest.main()
