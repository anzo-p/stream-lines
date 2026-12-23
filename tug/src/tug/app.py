import os

import boto3
from botocore.config import Config
from flask import Flask

from .aws.athena import Athena
from .aws.bedrock import Bedrock
from .aws.code_interpreter import CodeInterpreter
from .aws.guardrails import Guardrails
from .aws.live_settings import LiveSettingsParameter, live_settings_from_env
from .aws.memory import PreferenceMemory
from .http.api import register_routes
from .invocation import REQUEST_TIMEOUT
from .model_context.catalog import load_catalog
from .model_context.data_description import load_companies
from .model_context.sql.tables import AthenaTables
from .models import bedrock_models, question_helper_model
from .prompt_screen import PromptScreen
from .published_tables import PublishedTables
from .question_helper import QuestionHelper
from .work import AnswerWorkers
from .workflow import EquityResearchWorkflow


def create_app() -> Flask:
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
    live_settings = LiveSettingsParameter(
        boto3.client("ssm", region_name=region, config=quick_call),
        os.environ.get("TUG_LIVE_SETTINGS_PARAMETER"),
        defaults=live_settings_from_env(),
        logger=app.logger,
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
    prompt_screen = PromptScreen(
        guardrails, float(os.environ.get("TUG_PROMPT_INJECTION_THRESHOLD", "0.6"))
    )
    published_tables = PublishedTables(
        boto3.client("glue", region_name=region, config=aws_config), tables.catalog
    )
    workflow = EquityResearchWorkflow(
        athena=athena,
        bedrock=bedrock,
        prompt_screen=prompt_screen,
        published_tables=published_tables,
        tables=tables,
        logger=app.logger,
        interpreter=interpreter,
        memory=memory,
        live_settings=live_settings,
    )

    # Fewer than Gunicorn's request threads, so /ping is answered while Tug works.
    answer_workers = AnswerWorkers(max_workers=4)
    question_helper = QuestionHelper(
        bedrock=bedrock,
        model=question_helper_model(models),
        catalog=tables.catalog,
        companies=load_companies(),
        prompt_screen=prompt_screen,
        published_tables=published_tables,
    )
    register_routes(
        app,
        answer=workflow.answer,
        answer_workers=answer_workers,
        models=models,
        question_helper=question_helper,
    )
    return app
