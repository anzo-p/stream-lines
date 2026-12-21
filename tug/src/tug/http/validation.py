from ..conversation import MAX_PROMPT_CHARS

MAX_BODY_BYTES = 16_384
INVALID_PROMPT = f"Send a nonempty prompt or draft of at most {MAX_PROMPT_CHARS:,} characters."


def read_text(payload: object, name: str) -> str | None:
    """The prompt or the draft, when the payload has it and nothing else but a model."""
    if not isinstance(payload, dict) or set(payload) - {name, "model"}:
        return None
    text = payload.get(name)
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT_CHARS:
        return None
    return text
