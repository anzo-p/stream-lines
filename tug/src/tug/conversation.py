import json
from dataclasses import dataclass
from typing import Any, Literal

from .model_context.catalog import protocol_directory

CONVERSATION: dict[str, Any] = json.loads(
    (protocol_directory() / "conversations" / "settings.json").read_text(encoding="utf-8")
)
MAX_PROMPT_CHARS: int = CONVERSATION["maxPromptChars"]
MAX_MESSAGES_WITH_PROMPT: int = CONVERSATION["equityResearchLimits"]["maxMessages"]
MAX_CHARS_WITH_PROMPT: int = CONVERSATION["equityResearchLimits"]["maxChars"]


@dataclass(frozen=True)
class Turn:
    """A question or an answer of the conversation, as one message."""

    role: Literal["user", "assistant"]
    content: str

    def message(self) -> dict[str, Any]:
        """The turn as Bedrock reads a message, both in a conversation and in guardrail checks."""
        return {"role": self.role, "content": [{"text": self.content}]}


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
