import re
from dataclasses import replace
from time import monotonic

from .aws.bedrock import Conversation, ModelTurn
from .invocation import Invocation

THINKING = re.compile(r"<thinking\b[^>]*>.*?(?:</thinking\s*>|\Z)", re.IGNORECASE | re.DOTALL)


def ask_model(
    conversation: Conversation, invocation: Invocation, instruction: str | None = None
) -> ModelTurn:
    """The model's next turn, without the thinking in its text. Keeps its time, stop reason and
    tokens on the invocation."""
    invocation.require_to_go_on()
    invocation.report_progress(f"Asking {conversation.model_name}")
    asked_at = monotonic()
    with invocation.measure("bedrock"):
        turn = conversation.next_turn(invocation, instruction=instruction)
    invocation.record_stop_reason(turn.stop_reason)
    invocation.record_token_usage(turn.usage)
    invocation.report_progress(f"The model replied after {monotonic() - asked_at:.0f} s")
    invocation.require_to_go_on()
    return replace(turn, text=THINKING.sub("", turn.text).strip())
