import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, EndpointConnectionError
from fixtures import bars_catalog
from test_preferences import answering_workflow, ask

from tug.aws.live_settings import (
    LIVE_SETTINGS_MAX_AGE_SECONDS,
    LiveSettings,
    LiveSettingsParameter,
    live_settings_from_env,
)
from tug.model_context.catalog import Description
from tug.model_context.sql.tables import AthenaTables

NAME = "/stream-lines/tug/live-settings"
FORMAL = '{"dataDescriptions": "formal"}'


def ssm(*replies: str | Exception) -> Mock:
    """An SSM client that answers each read with the next reply: a value or an error."""
    client = Mock()
    client.get_parameter.side_effect = [
        reply if isinstance(reply, Exception) else {"Parameter": {"Name": NAME, "Value": reply}}
        for reply in replies
    ]
    return client


def ssm_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code}}, "GetParameter")


class LiveSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        clock = patch("tug.aws.live_settings.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def a_minute_later(self, parameter: LiveSettingsParameter) -> LiveSettings:
        self.now += LIVE_SETTINGS_MAX_AGE_SECONDS
        return parameter.current()

    def test_are_the_defaults_without_a_parameter_name(self) -> None:
        client = Mock()
        self.assertEqual(LiveSettingsParameter(client, None).current(), LiveSettings())
        self.assertEqual(LiveSettingsParameter().current().data_descriptions, "human")
        client.get_parameter.assert_not_called()

    def test_reads_the_parameter_again_once_a_minute(self) -> None:
        client = ssm(FORMAL, '{"dataDescriptions": "human"}')
        parameter = LiveSettingsParameter(client, NAME)

        self.assertEqual(parameter.current().data_descriptions, "formal")
        self.now += LIVE_SETTINGS_MAX_AGE_SECONDS - 1
        self.assertEqual(parameter.current().data_descriptions, "formal")
        self.assertEqual(self.a_minute_later(parameter).data_descriptions, "human")
        self.assertEqual(client.get_parameter.call_count, 2)
        client.get_parameter.assert_called_with(Name=NAME)

    def test_are_the_defaults_while_the_parameter_does_not_exist(self) -> None:
        parameter = LiveSettingsParameter(ssm(FORMAL, ssm_error("ParameterNotFound")), NAME)
        self.assertEqual(parameter.current().data_descriptions, "formal")
        self.assertEqual(self.a_minute_later(parameter), LiveSettings())

    def test_keep_the_last_good_settings_when_the_parameter_holds_something_else(self) -> None:
        documents = {
            "formal": "is not JSON",
            '["formal"]': "is not a JSON object",
            '{"dataDescription": "formal"}': "has an unknown key dataDescription",
            '{"dataDescriptions": "fancy"}': 'dataDescriptions must be one of "human", "formal"',
            '{"maxQueryAttempts": "4"}': "maxQueryAttempts must be a whole number",
            '{"maxQueryAttempts": true}': "maxQueryAttempts must be a whole number",
            '{"maxModelTurns": 1}': "maxModelTurns must be at least 2",
        }
        for document, problem in documents.items():
            with self.subTest(document=document):
                parameter = LiveSettingsParameter(ssm(FORMAL, document), NAME)
                parameter.current()
                with self.assertLogs("tug.aws.live_settings", "WARNING") as logs:
                    self.assertEqual(self.a_minute_later(parameter).data_descriptions, "formal")
                self.assertIn(f"Kept the live settings: {NAME} {problem}", logs.output[0])

    def test_limits_default_to_their_env_variables_and_the_parameter_overrides_them(self) -> None:
        from_env = live_settings_from_env(
            {"TUG_MAX_MODEL_TURNS": "8", "TUG_MAX_QUERY_ATTEMPTS": "5"}
        )
        parameter = LiveSettingsParameter(ssm('{"maxQueryAttempts": 4}'), NAME, defaults=from_env)

        self.assertEqual(from_env, LiveSettings(max_model_turns=8, max_query_attempts=5))
        self.assertEqual(live_settings_from_env({}), LiveSettings())
        self.assertEqual(parameter.current(), LiveSettings(max_model_turns=8, max_query_attempts=4))

    def test_keep_the_last_good_settings_when_the_parameter_can_not_be_read(self) -> None:
        failures = {
            "code=ThrottlingException": ssm_error("ThrottlingException"),
            "EndpointConnectionError": EndpointConnectionError(endpoint_url="https://ssm"),
        }
        for problem, failure in failures.items():
            with self.subTest(problem=problem):
                parameter = LiveSettingsParameter(ssm(FORMAL, failure), NAME)
                parameter.current()
                with self.assertLogs("tug.aws.live_settings", "WARNING") as logs:
                    self.assertEqual(self.a_minute_later(parameter).data_descriptions, "formal")
                self.assertIn(f"could not read {NAME} ({problem})", logs.output[0])

    def test_an_answer_reads_the_data_in_the_style_of_its_settings(self) -> None:
        workflow, model, _ = answering_workflow(memory=None)
        table = bars_catalog().tables[0]
        formal = replace(table, grain=Description(table.grain.human, "FORMAL GRAIN"))
        workflow.tables = AthenaTables(replace(bars_catalog(), tables=(formal,)))
        workflow.live_settings = LiveSettingsParameter(
            defaults=LiveSettings(data_descriptions="formal")
        )

        outcome, invocation, _ = ask(workflow, None)

        self.assertEqual(outcome, "answered")
        self.assertIn("FORMAL GRAIN", model.converse.call_args_list[0].kwargs["system"][0]["text"])
        self.assertEqual(invocation.summary(200)["data_descriptions"], "formal")

    def test_an_answer_keeps_to_the_limits_of_its_settings(self) -> None:
        workflow, model, _ = answering_workflow(memory=None)
        workflow.live_settings = LiveSettingsParameter(defaults=LiveSettings(max_query_attempts=3))

        outcome, _, _ = ask(workflow, None)

        self.assertEqual(outcome, "answered")
        self.assertIn(
            "up to 3 SQL attempts", model.converse.call_args_list[0].kwargs["system"][0]["text"]
        )
