from collections.abc import Sequence

from .aws.guardrails import PROMPT_INJECTION, Guardrails, GuardrailUnavailable
from .conversation import Turn
from .invocation import Invocation


class PromptScreen:
    """Blocks a prompt that the guardrail scores at or above the threshold as a prompt injection."""

    def __init__(self, guardrails: Guardrails, threshold: float) -> None:
        if not 0 < threshold <= 1:
            raise ValueError("TUG_PROMPT_INJECTION_THRESHOLD must be greater than 0 and at most 1.")
        self._guardrails = guardrails
        self._threshold = threshold

    def allows(
        self,
        prompt: str,
        invocation: Invocation,
        *,
        turns: Sequence[Turn] = (),
        beside_prompt: Sequence[str] = (),
    ) -> bool:
        """Screens the prompt together with the turns before it and the texts beside it, which all
        come from the user."""
        invocation.require_to_go_on()
        invocation.report_progress("Checking the prompt")
        try:
            with invocation.measure("guardrail"):
                score = self._guardrails.prompt_injection_score(
                    prompt, turns=turns, beside_prompt=beside_prompt
                )
        except GuardrailUnavailable as error:
            invocation.record_guardrail(
                PROMPT_INJECTION, decision="unavailable", error_code=error.code
            )
            raise
        invocation.require_to_go_on()
        blocked = score >= self._threshold
        invocation.record_guardrail(
            PROMPT_INJECTION, decision="block" if blocked else "allow", score=score
        )
        return not blocked
