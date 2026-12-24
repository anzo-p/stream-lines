"""The models Tug answers with, from the shared protocol/conversations/settings.json."""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from .aws.bedrock import BedrockModel
from .conversation import CONVERSATION

IN_USE = "inUse"
_SETTINGS = {
    "modelId": "model_id",
    "maxTokens": "max_tokens",
    "temperature": "temperature",
    "callsPerMinute": "calls_per_minute",
    "cachePrompt": "cache_prompt",
    "reasoningRequestFields": "reasoning_request_fields",
}


def bedrock_models(
    equity_research_models: Mapping[str, Any] = CONVERSATION["equityResearchModels"],
) -> dict[str, BedrockModel]:
    """The models in use by alias, and the default one also as "default"."""
    models = {}
    for alias, settings in equity_research_models["models"].items():
        status = settings.get("status")
        if status not in equity_research_models["statuses"]:
            raise ValueError(
                f"The model {alias} has the status {status}, not one of {sorted(equity_research_models['statuses'])}."
            )
        model_settings = {name: value for name, value in settings.items() if name != "status"}
        if unknown := set(model_settings) - set(_SETTINGS):
            raise ValueError(f"The model {alias} has unknown settings {sorted(unknown)}.")
        if status == IN_USE:
            models[alias] = BedrockModel(
                **{_SETTINGS[name]: value for name, value in model_settings.items()}
            )
    default = equity_research_models["default"]
    if default not in models:
        raise ValueError(
            f"The default model {default} is not one of the models in use, {sorted(models)}."
        )
    models["default"] = models[default]
    return models


def question_helper_model(
    models: Mapping[str, BedrockModel],
    question_helper: Mapping[str, Any] = CONVERSATION["questionHelper"],
) -> BedrockModel:
    """The question helper's model, without its reasoning, so that suggestions come quickly."""
    alias = question_helper["model"]
    if alias not in models:
        raise ValueError(
            f"The question helper's model {alias} is not one of the models in use, {sorted(models)}."
        )
    return replace(models[alias], reasoning_request_fields=None)
