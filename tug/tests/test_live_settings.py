import unittest
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, EndpointConnectionError
from test_preferences import PROMPT, answering_workflow, ask

from tug.aws.bedrock import BedrockModel
from tug.aws.live_settings import (
    LIVE_SETTINGS_MAX_AGE_SECONDS,
    LiveSettings,
    LiveSettingsParameter,
    live_settings_environment,
    live_settings_from_env,
)
from tug.invocation import Invocation
from tug.model_context.guidance import Guidance
from tug.model_context.instructions import INDICATOR_CHOICE

NAME = "/stream-lines/tug/live-settings"
EIGHT_ATTEMPTS = '{"maxQueryAttempts": 8}'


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
        self.assertEqual(LiveSettingsParameter().current().max_query_attempts, 10)
        client.get_parameter.assert_not_called()

    def test_reads_the_parameter_again_once_a_minute(self) -> None:
        client = ssm(EIGHT_ATTEMPTS, '{"maxQueryAttempts": 4}')
        parameter = LiveSettingsParameter(client, NAME)

        self.assertEqual(parameter.current().max_query_attempts, 8)
        self.now += LIVE_SETTINGS_MAX_AGE_SECONDS - 1
        self.assertEqual(parameter.current().max_query_attempts, 8)
        self.assertEqual(self.a_minute_later(parameter).max_query_attempts, 4)
        self.assertEqual(client.get_parameter.call_count, 2)
        client.get_parameter.assert_called_with(Name=NAME)

    def test_are_the_defaults_while_the_parameter_does_not_exist(self) -> None:
        parameter = LiveSettingsParameter(ssm(EIGHT_ATTEMPTS, ssm_error("ParameterNotFound")), NAME)
        self.assertEqual(parameter.current().max_query_attempts, 8)
        self.assertEqual(self.a_minute_later(parameter), LiveSettings())

    def test_keep_the_last_good_settings_when_the_parameter_holds_something_else(self) -> None:
        documents = {
            "eight": "is not JSON",
            "[8]": "is not a JSON object",
            '{"maxQueryAttempt": 8}': "has an unknown key maxQueryAttempt",
            '{"maxQueryAttempts": "4"}': "maxQueryAttempts must be a whole number",
            '{"maxQueryAttempts": true}': "maxQueryAttempts must be a whole number",
            '{"maxModelTurns": 1}': "maxModelTurns must be at least 2",
            '{"guidance": "wild"}': "guidance must be one of guided, exploratory",
            '{"guidance": 1}': "guidance must be one of guided, exploratory",
            '{"guidance": "GUIDED"}': "guidance must be one of guided, exploratory",
        }
        for document, problem in documents.items():
            with self.subTest(document=document):
                parameter = LiveSettingsParameter(ssm(EIGHT_ATTEMPTS, document), NAME)
                parameter.current()
                with self.assertLogs("tug.aws.live_settings", "WARNING") as logs:
                    self.assertEqual(self.a_minute_later(parameter).max_query_attempts, 8)
                self.assertIn(f"Kept the live settings: {NAME} {problem}", logs.output[0])

    def test_limits_default_to_their_env_variables_and_the_parameter_overrides_them(self) -> None:
        from_env = live_settings_from_env(
            {"TUG_MAX_MODEL_TURNS": "8", "TUG_MAX_QUERY_ATTEMPTS": "5"}
        )
        parameter = LiveSettingsParameter(ssm('{"maxQueryAttempts": 4}'), NAME, defaults=from_env)

        self.assertEqual(from_env, LiveSettings(max_model_turns=8, max_query_attempts=5))
        self.assertEqual(live_settings_from_env({}), LiveSettings())
        self.assertEqual(parameter.current(), LiveSettings(max_model_turns=8, max_query_attempts=4))

    def test_guidance_is_guided_unless_its_env_variable_or_the_parameter_says_otherwise(
        self,
    ) -> None:
        from_env = live_settings_from_env({"TUG_GUIDANCE": "exploratory"})
        parameter = LiveSettingsParameter(ssm('{"guidance": "guided"}'), NAME, defaults=from_env)

        self.assertIs(LiveSettings().guidance, Guidance.GUIDED)
        self.assertIs(from_env.guidance, Guidance.EXPLORATORY)
        self.assertIs(parameter.current().guidance, Guidance.GUIDED)
        with self.assertRaises(ValueError):
            live_settings_from_env({"TUG_GUIDANCE": "wild"})

    def test_settings_as_env_variables_read_back_as_the_same_settings(self) -> None:
        settings = LiveSettings(
            guidance=Guidance.EXPLORATORY,
            max_model_turns=7,
            max_python_sessions=3,
            max_query_attempts=4,
        )
        environment = live_settings_environment(settings)

        self.assertEqual(
            environment,
            {
                "TUG_GUIDANCE": "exploratory",
                "TUG_MAX_MODEL_TURNS": "7",
                "TUG_MAX_PYTHON_SESSIONS": "3",
                "TUG_MAX_QUERY_ATTEMPTS": "4",
            },
        )
        self.assertEqual(live_settings_from_env(environment), settings)

    def test_keep_the_last_good_settings_when_the_parameter_can_not_be_read(self) -> None:
        failures = {
            "code=ThrottlingException": ssm_error("ThrottlingException"),
            "EndpointConnectionError": EndpointConnectionError(endpoint_url="https://ssm"),
        }
        for problem, failure in failures.items():
            with self.subTest(problem=problem):
                parameter = LiveSettingsParameter(ssm(EIGHT_ATTEMPTS, failure), NAME)
                parameter.current()
                with self.assertLogs("tug.aws.live_settings", "WARNING") as logs:
                    self.assertEqual(self.a_minute_later(parameter).max_query_attempts, 8)
                self.assertIn(f"could not read {NAME} ({problem})", logs.output[0])

    def test_an_answer_keeps_to_the_limits_of_its_settings(self) -> None:
        workflow, model, _ = answering_workflow(memory=None)
        workflow.live_settings = LiveSettingsParameter(defaults=LiveSettings(max_query_attempts=3))

        outcome, _, _ = ask(workflow, None)

        self.assertEqual(outcome, "answered")
        self.assertIn(
            "up to 3 SQL attempts", model.converse.call_args_list[0].kwargs["system"][0]["text"]
        )

    def test_an_answer_follows_the_guidance_of_its_question_or_else_its_settings(self) -> None:
        for setting in Guidance:
            for asked in (None, *Guidance):
                with self.subTest(setting=setting.value, asked=asked):
                    workflow, model, _ = answering_workflow(memory=None)
                    workflow.live_settings = LiveSettingsParameter(
                        defaults=LiveSettings(guidance=setting)
                    )
                    invocation = Invocation()
                    reported: list[str] = []
                    invocation.report_guidance = reported.append

                    outcome, _ = workflow.answer(
                        PROMPT, invocation, model=BedrockModel("fixture"), guidance=asked
                    )

                    used = asked or setting
                    system = model.converse.call_args_list[0].kwargs["system"][0]["text"]
                    self.assertEqual(outcome, "answered")
                    self.assertIn(INDICATOR_CHOICE[used], system)
                    self.assertEqual(reported, [used.value])
                    self.assertEqual(invocation.summary(200)["guidance"], used.value)
