import json
import os
import unittest
from unittest.mock import patch

from tug.app import MODELS_FILE, bedrock_models
from tug.aws.bedrock import BedrockModel

ONE_MODEL = '{"fixture": {"model_id": "fixture-model"}}'


class ModelsTests(unittest.TestCase):
    def test_reads_every_model_and_the_default_from_models_json(self) -> None:
        listing = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        with patch.dict(os.environ, clear=True):
            models = bedrock_models()

        self.assertEqual(set(models), {*listing["models"], "default"})
        self.assertIs(models["default"], models[listing["default"]])
        self.assertTrue(all(isinstance(model, BedrockModel) for model in models.values()))

    def test_the_deployed_settings_win_over_models_json(self) -> None:
        settings = {"TUG_BEDROCK_MODELS": ONE_MODEL, "TUG_DEFAULT_MODEL": "fixture"}
        with patch.dict(os.environ, settings, clear=True):
            models = bedrock_models()

        self.assertEqual(
            models, {name: BedrockModel("fixture-model") for name in ("fixture", "default")}
        )

    def test_rejects_a_default_that_is_not_a_model(self) -> None:
        settings = {"TUG_BEDROCK_MODELS": ONE_MODEL, "TUG_DEFAULT_MODEL": "ergo"}
        with (
            patch.dict(os.environ, settings, clear=True),
            self.assertRaisesRegex(ValueError, "ergo is not one of"),
        ):
            bedrock_models()
