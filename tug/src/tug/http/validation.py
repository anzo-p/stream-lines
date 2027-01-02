import re
from typing import TypeGuard

from ..conversation import MAX_CHARS_WITH_PROMPT, MAX_MESSAGES_WITH_PROMPT, MAX_PROMPT_CHARS, Turn
from ..model_context.guidance import Guidance

# \uXXXX\uXXXX: a character outside the Basic Multilingual Plane, escaped in JSON.
MAX_JSON_BYTES_PER_CHAR = 12
JSON_BYTES_PER_MESSAGE = 64
JSON_BYTES_AROUND_MESSAGES = 1024
MAX_BODY_BYTES = (
    MAX_CHARS_WITH_PROMPT * MAX_JSON_BYTES_PER_CHAR
    + MAX_MESSAGES_WITH_PROMPT * JSON_BYTES_PER_MESSAGE
    + JSON_BYTES_AROUND_MESSAGES
)
INVALID_PROMPT = f"Send a nonempty prompt or draft of at most {MAX_PROMPT_CHARS:,} characters."
INVALID_TURNS = (
    "Send nonempty turns that go from a question to its answer, with questions of at most "
    f"{MAX_PROMPT_CHARS:,} characters. Together with the prompt, send at most "
    f"{MAX_MESSAGES_WITH_PROMPT} messages and {MAX_CHARS_WITH_PROMPT:,} characters."
)
INVALID_ACTOR_ID = "Send the actor ID as 64 lowercase hexadecimal digits, or leave it out."
INVALID_QUESTION_ID = "Send the question ID as a UUID."
INVALID_GUIDANCE = (
    f"Send the mode as one of {', '.join(mode.value for mode in Guidance)}, or leave it out."
)
ROLES_IN_TURN = ("user", "assistant")
ACTOR_ID = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def read_text(payload: object, name: str, *, beside: frozenset[str] = frozenset()) -> str | None:
    """The prompt or the draft, when the payload has it and no fields other than those beside."""
    if not isinstance(payload, dict) or set(payload) - {name, *beside}:
        return None
    text = payload.get(name)
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT_CHARS:
        return None
    return text


def is_actor_id(actor_id: object) -> bool:
    return isinstance(actor_id, str) and ACTOR_ID.fullmatch(actor_id) is not None


def is_uuid(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and UUID.fullmatch(value) is not None


def read_guidance(guidance: object) -> Guidance | None:
    """The mode, or None unless it is one that Tug knows."""
    known = {mode.value: mode for mode in Guidance}
    return known.get(guidance) if isinstance(guidance, str) else None


def read_turns(turns: object, prompt: str) -> list[Turn] | None:
    """The turns before the prompt, or None unless they go from a question to its answer, and
    they fit the limits together with the prompt."""
    if not isinstance(turns, list) or len(turns) % 2 or len(turns) + 1 > MAX_MESSAGES_WITH_PROMPT:
        return None
    read = []
    for index, turn in enumerate(turns):
        if not isinstance(turn, dict) or set(turn) != {"role", "content"}:
            return None
        role, content = turn["role"], turn["content"]
        if role != ROLES_IN_TURN[index % 2] or not isinstance(content, str) or not content.strip():
            return None
        if role == "user" and len(content) > MAX_PROMPT_CHARS:
            return None
        read.append(Turn(role, content))
    if len(prompt) + sum(len(turn.content) for turn in read) > MAX_CHARS_WITH_PROMPT:
        return None
    return read
