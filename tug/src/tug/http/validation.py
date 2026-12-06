MAX_BODY_BYTES = 16_384
MAX_PROMPT_CHARS = 4_000
INVALID_PROMPT = f"Send a nonempty prompt of at most {MAX_PROMPT_CHARS:,} characters."


def read_prompt(request):
    payload = request.get_json(silent=True)
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT_CHARS:
        return None
    return prompt
