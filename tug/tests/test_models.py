import json
import unittest

from tug.aws.bedrock import BedrockModel
from tug.conversation import bedrock_models
from tug.model_context.catalog import protocol_directory


class ModelsTests(unittest.TestCase):
    def test_reads_every_model_and_the_default_from_the_shared_file(self) -> None:
        conversation = (protocol_directory() / "conversation.json").read_text(encoding="utf-8")
        listing = json.loads(conversation)["tugModels"]
        models = bedrock_models()

        self.assertEqual(set(models), {*listing["models"], "default"})
        self.assertIs(models["default"], models[listing["default"]])

    def test_maps_each_setting_to_the_model(self) -> None:
        settings = {
            "modelId": "fixture-model",
            "maxTokens": 10,
            "temperature": 0,
            "callsPerMinute": 9,
            "cachePrompt": True,
        }
        model = BedrockModel("fixture-model", 10, 0, 9, cache_prompt=True)

        self.assertEqual(
            bedrock_models({"default": "fixture", "models": {"fixture": settings}}),
            {"fixture": model, "default": model},
        )

    def test_names_each_model_and_its_version(self) -> None:
        models = bedrock_models()

        self.assertEqual(
            {alias: model.name for alias, model in models.items() if alias != "default"},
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

    def test_rejects_unknown_settings_and_a_default_that_is_not_a_model(self) -> None:
        with self.assertRaisesRegex(ValueError, r"unknown settings \['max_tokens'\]"):
            bedrock_models({"default": "x", "models": {"x": {"modelId": "x", "max_tokens": 1}}})
        with self.assertRaisesRegex(ValueError, "ergo is not one of"):
            bedrock_models({"default": "ergo", "models": {"x": {"modelId": "x"}}})


if __name__ == "__main__":
    unittest.main()
