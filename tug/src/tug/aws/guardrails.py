from collections.abc import Sequence
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from ..conversation import Turn, messages

PROMPT_INJECTION = "PROMPT_INJECTION"


class GuardrailUnavailable(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Guardrails:
    def __init__(self, client: Any) -> None:
        self._client = client

    def prompt_injection_score(
        self, prompt: str, *, turns: Sequence[Turn] = (), beside_prompt: Sequence[str] = ()
    ) -> float:
        """One score for the prompt, the turns before it and the texts beside it."""
        try:
            response = self._client.invoke_guardrail_checks(
                messages=messages(prompt, turns, beside_prompt),
                checks={"promptAttack": {"categories": [{"category": PROMPT_INJECTION}]}},
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", type(error).__name__)
            raise GuardrailUnavailable(code) from error
        except BotoCoreError as error:
            raise GuardrailUnavailable(type(error).__name__) from error

        try:
            findings = response["results"]["promptAttack"]["results"]
            (score,) = (
                item["severityScore"] for item in findings if item["category"] == PROMPT_INJECTION
            )
        except (KeyError, TypeError, ValueError):
            raise GuardrailUnavailable("InvalidGuardrailResponse") from None
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise GuardrailUnavailable("InvalidGuardrailResponse")
        return score
