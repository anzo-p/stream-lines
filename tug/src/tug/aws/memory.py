from datetime import datetime, timezone
from typing import Any

from ..conversation import CONVERSATION

PREFERENCES_NAMESPACE: str = CONVERSATION["preferences"]["namespace"]
MAX_PREFERENCES = 5
# A preference takes a sentence or two. Tug leaves out a longer record rather than pay for it in
# every model call of the answer.
MAX_PREFERENCE_CHARS = 1_000


class PreferenceMemory:
    """The preferences that AgentCore Memory notes in the background from each user's questions
    and Tug's answers."""

    def __init__(self, client: Any, memory_id: str) -> None:
        self._client = client
        self._memory_id = memory_id

    def preferences(self, actor_id: str, prompt: str) -> list[str]:
        """The user's preferences that come closest to the prompt."""
        response = self._client.retrieve_memory_records(
            memoryId=self._memory_id,
            namespace=PREFERENCES_NAMESPACE.format(actorId=actor_id),
            searchCriteria={"searchQuery": prompt, "topK": MAX_PREFERENCES},
            maxResults=MAX_PREFERENCES,
        )
        texts = (record["content"].get("text", "") for record in response["memoryRecordSummaries"])
        return [text for text in texts if text.strip() and len(text) <= MAX_PREFERENCE_CHARS]

    def keep(self, actor_id: str, prompt: str, answer: str) -> None:
        """Keeps the question and the answer, for AgentCore to note the user's preferences from."""
        self._client.create_event(
            memoryId=self._memory_id,
            actorId=actor_id,
            # All of a user's questions are one session, so AgentCore reads each with the ones
            # before it.
            sessionId=actor_id,
            eventTimestamp=datetime.now(timezone.utc),
            payload=[
                {"conversational": {"role": "USER", "content": {"text": prompt}}},
                {"conversational": {"role": "ASSISTANT", "content": {"text": answer}}},
            ],
        )
