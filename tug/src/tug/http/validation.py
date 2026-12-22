from ..conversation import MAX_CHARS_WITH_PROMPT, MAX_MESSAGES_WITH_PROMPT, MAX_PROMPT_CHARS, Turn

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
ROLES_IN_TURN = ("user", "assistant")


def read_text(payload: object, name: str, *, beside: frozenset[str] = frozenset()) -> str | None:
    """The prompt or the draft, when the payload has it and no fields other than those beside."""
    if not isinstance(payload, dict) or set(payload) - {name, *beside}:
        return None
    text = payload.get(name)
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT_CHARS:
        return None
    return text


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
