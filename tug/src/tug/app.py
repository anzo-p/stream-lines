import os

import boto3
from botocore.config import Config
from flask import Flask

from .aws.athena import Athena
from .aws.bedrock import Bedrock
from .aws.code_interpreter import CodeInterpreter
from .aws.guardrails import Guardrails
from .aws.live_settings import LiveSettings, LiveSettingsParameter
from .aws.memory import PreferenceMemory
from .deadline import REQUEST_TIMEOUT, AnswerWorkers
from .http.api import register_routes
from .model_context.catalog import load_catalog
from .model_context.data_description import load_companies
from .model_context.sql.tables import AthenaTables
from .models import bedrock_models, question_helper_model
from .question_helper import QuestionHelper
from .workflow import EquityResearchWorkflow


def create_app(live_settings: LiveSettings | None = None) -> Flask:
    """With live_settings, Tug keeps to them instead of reading its live settings parameter."""
    app = Flask(__name__)

    region = os.environ["AWS_REGION"]
    aws_config = Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2})
    athena = Athena(
        boto3.client("athena", region_name=region, config=aws_config),
        s3=boto3.client("s3", region_name=region, config=aws_config),
        workgroup=os.environ["TUG_ATHENA_WORKGROUP"],
        logger=app.logger,
    )
    # Refuses to start unless protocol/datasets fully describes every Athena table.
    tables = AthenaTables(load_catalog())
    bedrock = Bedrock(
        boto3.client(
            "bedrock-runtime", region_name=region, config=aws_config.merge(Config(read_timeout=60))
        ),
    )
    models = bedrock_models()
    quick_call = Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1})
    guardrails = Guardrails(boto3.client("bedrock-runtime", region_name=region, config=quick_call))
    live_settings_parameter = (
        LiveSettingsParameter(defaults=live_settings)
        if live_settings
        else LiveSettingsParameter(
            boto3.client("ssm", region_name=region, config=quick_call),
            os.environ.get("TUG_LIVE_SETTINGS_PARAMETER"),
            logger=app.logger,
        )
    )
    preferences_memory_id = os.environ.get("TUG_PREFERENCES_MEMORY_ID")
    memory = None
    if preferences_memory_id:
        memory = PreferenceMemory(
            boto3.client("bedrock-agentcore", region_name=region, config=quick_call),
            preferences_memory_id,
        )
    interpreter_id = os.environ.get("TUG_CODE_INTERPRETER_ID")
    interpreter = None
    if interpreter_id:
        interpreter = CodeInterpreter(
            boto3.client(
                "bedrock-agentcore",
                region_name=region,
                config=Config(
                    connect_timeout=3,
                    # Stays above the sandbox's own generous session timeout (see
                    # code_interpreter.py) so a long-running analysis gets a real result
                    # instead of the socket giving up on it first.
                    read_timeout=REQUEST_TIMEOUT + 10,
                    retries={"total_max_attempts": 1},
                ),
            ),
            interpreter_id,
            app.logger,
        )
    workflow = EquityResearchWorkflow(
        athena=athena,
        glue=boto3.client("glue", region_name=region, config=aws_config),
        bedrock=bedrock,
        guardrails=guardrails,
        guardrail_threshold=float(os.environ.get("TUG_PROMPT_INJECTION_THRESHOLD", "0.6")),
        max_query_attempts=int(os.environ.get("TUG_MAX_QUERY_ATTEMPTS", "12")),
        max_python_sessions=int(os.environ.get("TUG_MAX_PYTHON_SESSIONS", "6")),
        max_model_turns=int(os.environ.get("TUG_MAX_MODEL_TURNS", "20")),
        tables=tables,
        logger=app.logger,
        interpreter=interpreter,
        memory=memory,
        live_settings=live_settings_parameter,
    )

    # Fewer than Gunicorn's request threads, so /ping is answered while Tug works.
    answer_workers = AnswerWorkers(max_workers=4)
    question_helper = QuestionHelper(
        bedrock=bedrock,
        model=question_helper_model(models),
        catalog=tables.catalog,
        companies=load_companies(),
        prompt_is_allowed=workflow.prompt_is_allowed,
        published_tables=workflow.published_tables,
        live_settings=live_settings_parameter,
    )
    register_routes(
        app,
        answer=workflow.answer,
        answer_workers=answer_workers,
        models=models,
        question_helper=question_helper,
    )
    return app
