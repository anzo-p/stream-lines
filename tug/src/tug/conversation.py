import json
from collections.abc import Mapping
from typing import Any

from .aws.bedrock import BedrockModel
from .model_context.catalog import protocol_directory

CONVERSATION: dict[str, Any] = json.loads(
    (protocol_directory() / "conversation.json").read_text(encoding="utf-8")
)
MAX_PROMPT_CHARS: int = CONVERSATION["maxPromptChars"]

_MODEL_SETTINGS = {
    "modelId": "model_id",
    "maxTokens": "max_tokens",
    "temperature": "temperature",
    "callsPerMinute": "calls_per_minute",
    "cachePrompt": "cache_prompt",
}


def bedrock_models(
    tug_models: Mapping[str, Any] = CONVERSATION["tugModels"],
) -> dict[str, BedrockModel]:
    """The models by alias, and the default one also as "default"."""
    models = {}
    for alias, settings in tug_models["models"].items():
        if unknown := set(settings) - set(_MODEL_SETTINGS):
            raise ValueError(f"The model {alias} has unknown settings {sorted(unknown)}.")
        models[alias] = BedrockModel(
            **{_MODEL_SETTINGS[name]: value for name, value in settings.items()}
        )
    default = tug_models["default"]
    if default not in models:
        raise ValueError(f"The default model {default} is not one of {sorted(models)}.")
    models["default"] = models[default]
    return models
