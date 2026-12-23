import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .model_context.catalog import protocol_directory

CONVERSATION: dict[str, Any] = json.loads(
    (protocol_directory() / "conversations" / "settings.json").read_text(encoding="utf-8")
)
MAX_PROMPT_CHARS: int = CONVERSATION["maxPromptChars"]
MAX_MESSAGES_WITH_PROMPT: int = CONVERSATION["equityResearchLimits"]["maxMessages"]
MAX_CHARS_WITH_PROMPT: int = CONVERSATION["equityResearchLimits"]["maxChars"]


class FailureCode:
    """The failure codes of settings.json that Tug sends for code to act on."""

    MODEL_UNAVAILABLE: str = CONVERSATION["failureCodes"]["codes"]["modelUnavailable"]
    STOPPED: str = CONVERSATION["failureCodes"]["codes"]["stopped"]
    UNSUPPORTED_MODEL: str = CONVERSATION["failureCodes"]["codes"]["unsupportedModel"]


@dataclass(frozen=True)
class Turn:
    """A question or an answer of the conversation, as one message."""

    role: Literal["user", "assistant"]
    content: str

    def message(self) -> dict[str, Any]:
        """The turn as Bedrock reads a message."""
        return {"role": self.role, "content": [{"text": self.content}]}


def messages(
    prompt: str, turns: Sequence[Turn] = (), beside_prompt: Sequence[str] = ()
) -> list[dict[str, Any]]:
    """The turns, then the prompt with the texts beside it in its message, as Bedrock reads them
    both in a conversation and in guardrail checks."""
    question = Turn("user", prompt).message()
    question["content"].extend({"text": text} for text in beside_prompt)
    return [*(turn.message() for turn in turns), question]


def patience_seconds(name: str, patience: dict[str, Any] = CONVERSATION["patience"]) -> int:
    """How long a part waits: its own seconds, or a margin after the part it waits for."""
    total, seen = 0, set()
    while "seconds" not in patience[name]:
        if name in seen:
            raise ValueError(f"The patience of {name} depends on itself.")
        seen.add(name)
        if patience[name]["plusSeconds"] <= 0:
            raise ValueError(f"The patience of {name} must outlast {patience[name]['after']}.")
        total += patience[name]["plusSeconds"]
        name = patience[name]["after"]
    return total + int(patience[name]["seconds"])
