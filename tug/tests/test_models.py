import unittest
from typing import Any

from tug.aws.bedrock import BedrockModel
from tug.conversation import CONVERSATION
from tug.models import bedrock_models

STATUSES = {"inUse": "", "pending": "", "planned": ""}


def listing(default: str, **models: dict[str, Any]) -> dict[str, Any]:
    return {"statuses": STATUSES, "default": default, "models": models}


class ModelsTests(unittest.TestCase):
    def test_reads_the_models_in_use_and_the_default_from_the_shared_file(self) -> None:
        equity_research_models = CONVERSATION["equityResearchModels"]
        in_use = {
            alias
            for alias, model in equity_research_models["models"].items()
            if model["status"] == "inUse"
        }
        models = bedrock_models()

        self.assertEqual(set(models), {*in_use, "default"})
        self.assertIs(models["default"], models[equity_research_models["default"]])

    def test_maps_each_setting_to_the_model(self) -> None:
        settings = {
            "status": "inUse",
            "modelId": "fixture-model",
            "maxTokens": 10,
            "temperature": 0,
            "callsPerMinute": 9,
            "cachePrompt": True,
            "reasoningRequestFields": {"reasoningConfig": {"type": "enabled"}},
        }
        model = BedrockModel(
            "fixture-model",
            10,
            0,
            9,
            cache_prompt=True,
            reasoning_request_fields={"reasoningConfig": {"type": "enabled"}},
        )

        self.assertEqual(
            bedrock_models(listing("fixture", fixture=settings)),
            {"fixture": model, "default": model},
        )

    def test_leaves_out_models_that_are_not_in_use(self) -> None:
        models = bedrock_models(
            listing(
                "used",
                used={"status": "inUse", "modelId": "used"},
                waiting={"status": "pending", "modelId": "waiting"},
                later={"status": "planned", "modelId": "later"},
            )
        )

        self.assertEqual(set(models), {"used", "default"})

    def test_names_each_model_and_its_version(self) -> None:
        names = {
            alias: BedrockModel(model["modelId"]).name
            for alias, model in CONVERSATION["equityResearchModels"]["models"].items()
        }

        self.assertEqual(
            names,
            {
                "astra": "gpt-6.2-astra",
                "ergo": "ergo-1.0",
                "gpt": "gpt-6.2-sol",
                "nova": "nova-2-lite-v1:0",
                "opus": "claude-opus-5-5",
                "sonnet": "claude-sonnet-5-5",
            },
        )
        self.assertEqual(BedrockModel("openai.gpt-6.2-astra").name, "gpt-6.2-astra")
        self.assertEqual(BedrockModel("fixture").name, "fixture")

    def test_rejects_unknown_statuses_and_settings_and_a_default_not_in_use(self) -> None:
        for equity_research_models, problem in (
            (listing("x", x={"status": "maybe", "modelId": "x"}), "status maybe"),
            (listing("x", x={"status": "inUse", "modelId": "x", "max_tokens": 1}), "max_tokens"),
            (listing("x", x={"status": "pending", "modelId": "x"}), "not one of the models in use"),
        ):
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, problem):
                bedrock_models(equity_research_models)


if __name__ == "__main__":
    unittest.main()
