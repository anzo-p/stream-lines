import re
from dataclasses import replace
from time import monotonic

from .aws.bedrock import Conversation, ModelTurn
from .invocation import Invocation, ModelCall

THINKING = re.compile(r"<thinking\b[^>]*>.*?(?:</thinking\s*>|\Z)", re.IGNORECASE | re.DOTALL)


def ask_model(
    conversation: Conversation,
    invocation: Invocation,
    instruction: str | None = None,
    *,
    turn_number: int | None = None,
    max_turns: int | None = None,
) -> ModelTurn:
    """The model's next turn, without the thinking in its text. Keeps its time, stop reason,
    tokens and sizes on the invocation."""
    invocation.require_to_go_on()
    asking = f"Asking {conversation.model_name}"
    if turn_number is not None and max_turns is not None:
        asking += f", turn {turn_number} (max {max_turns})"
    invocation.report_progress(asking)
    asked_at = monotonic()
    with invocation.measure("bedrock"):
        turn = conversation.next_turn(invocation, instruction=instruction)
    replied_after = monotonic() - asked_at
    invocation.record_model_call(
        ModelCall(
            model_id=conversation.model_id,
            stop_reason=turn.stop_reason,
            tools=tuple(call.name for call in turn.tool_calls),
            usage=turn.usage,
            sizes=turn.sizes,
            bedrock_ms=round(1000 * replied_after),
        )
    )
    replied = f"The model replied after {replied_after:.0f} s"
    if turn.usage.output:
        replied += f" and wrote {turn.usage.output:,} tokens"
    invocation.report_progress(replied)
    invocation.require_to_go_on()
    return replace(turn, text=THINKING.sub("", turn.text).strip())
