import unittest
from threading import Timer
from time import monotonic
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from tug.aws.bedrock import Bedrock, BedrockModel, Conversation
from tug.aws.pacing import CallPacer
from tug.invocation import Invocation, RequestDeadlineExceeded, RequestStopped

ANSWER = {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "40 bars."}]}}}


class PacingTests(unittest.TestCase):
    def waits(self, seconds_between_calls: float, calls: int) -> list[float]:
        """The waits at ten calls a minute, when other work fills the time between the calls."""
        pacer = CallPacer(calls_per_minute=10)
        now = 1000.0
        waits = []
        for _ in range(calls):
            with patch("tug.aws.pacing.monotonic", return_value=now):
                wait = pacer.reserve()
            waits.append(round(wait, 3))
            now += wait + seconds_between_calls
        return waits

    def test_the_first_calls_go_at_once_and_the_rest_keep_the_rate(self) -> None:
        self.assertEqual(self.waits(0, 8), [0, 0, 0, 0, 0, 6, 6, 6])

    def test_time_spent_on_other_work_counts_as_waiting(self) -> None:
        self.assertEqual(self.waits(6, 20), [0] * 20)
        self.assertEqual(self.waits(4, 20)[-3:], [2, 2, 2])

    def test_conversations_with_the_same_model_share_the_pace(self) -> None:
        client = Mock()
        client.converse.return_value = ANSWER
        bedrock = Bedrock(client)
        updates: list[str] = []
        invocation = Invocation()
        invocation.report_progress = updates.append
        with patch.object(Invocation, "pause") as pause:
            for calls_per_minute in (10, None):
                model = BedrockModel(f"paced-{calls_per_minute}", calls_per_minute=calls_per_minute)
                for _ in range(6):
                    bedrock.start_conversation("Question", "", [], model=model).next_turn(
                        invocation
                    )
        self.assertEqual(client.converse.call_count, 12)
        pause.assert_called_once()
        self.assertEqual(updates, ["Pausing 6 s before asking the model"])

    def test_does_not_wait_past_the_deadline(self) -> None:
        client = Mock()
        client.converse.return_value = ANSWER
        conversation = Bedrock(client).start_conversation(
            "Question", "", [], model=BedrockModel("paced", calls_per_minute=1)
        )
        invocation = Invocation()
        invocation.deadline = monotonic() + 10
        for _ in range(5):
            conversation.next_turn(invocation)
        with patch.object(Invocation, "pause") as pause, self.assertRaises(RequestDeadlineExceeded):
            conversation.next_turn(invocation)
        pause.assert_not_called()

    def test_a_stop_ends_the_pacing_wait_without_asking_the_model(self) -> None:
        client = Mock()
        client.converse.return_value = ANSWER
        conversation = Bedrock(client).start_conversation(
            "Question", "", [], model=BedrockModel("paced", calls_per_minute=1)
        )
        invocation = Invocation()
        for _ in range(5):
            conversation.next_turn(invocation)

        self.assert_a_stop_ends_the_wait(conversation, invocation)

        self.assertEqual(client.converse.call_count, 5)

    def test_a_stop_ends_the_wait_to_ask_a_busy_model_again(self) -> None:
        client = Mock()
        client.converse.side_effect = ClientError(
            {"Error": {"Code": "ThrottlingException"}}, "Converse"
        )
        conversation = Bedrock(client).start_conversation(
            "Question", "", [], model=BedrockModel("busy")
        )

        with patch("tug.aws.bedrock.uniform", return_value=60):
            self.assert_a_stop_ends_the_wait(conversation, Invocation())

        client.converse.assert_called_once()

    def assert_a_stop_ends_the_wait(
        self, conversation: Conversation, invocation: Invocation
    ) -> None:
        Timer(0.1, invocation.stop).start()
        started = monotonic()
        with self.assertRaises(RequestStopped):
            conversation.next_turn(invocation)
        self.assertLess(monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
