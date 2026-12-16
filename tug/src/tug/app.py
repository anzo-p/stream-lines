import json
import os
from pathlib import Path

import boto3
from botocore.config import Config
from flask import Flask

from .aws.athena import Athena
from .aws.bedrock import Bedrock, BedrockModel
from .aws.code_interpreter import CodeInterpreter
from .aws.guardrails import Guardrails
from .deadline import REQUEST_TIMEOUT, AnswerWorkers
from .http.api import register_routes
from .model_context.catalog import load_catalog
from .model_context.sql.tables import AthenaTables
from .workflow import MarketDataWorkflow

# A source checkout: stream-lines/tug/src/tug/app.py
MODELS_FILE = Path(__file__).resolve().parents[2] / "models.json"


def bedrock_models() -> dict[str, BedrockModel]:
    """The models by alias, and the default one also as "default". TUG_BEDROCK_MODELS and
    TUG_DEFAULT_MODEL win over tug/models.json, which only a source checkout has."""
    listing = json.loads(MODELS_FILE.read_text(encoding="utf-8")) if MODELS_FILE.exists() else {}
    configured = os.environ.get("TUG_BEDROCK_MODELS")
    profiles = json.loads(configured) if configured else listing.get("models")
    default = os.environ.get("TUG_DEFAULT_MODEL") or listing.get("default")
    if not profiles or not default:
        raise RuntimeError("Set TUG_BEDROCK_MODELS and TUG_DEFAULT_MODEL, or add tug/models.json.")
    models = {alias: BedrockModel(**profile) for alias, profile in profiles.items()}
    if default not in models:
        raise ValueError(f"The default model {default} is not one of {sorted(models)}.")
    models["default"] = models[default]
    return models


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
    # Refuses to start unless protocol/json-schema fully describes every Athena table.
    tables = AthenaTables(load_catalog())
    bedrock = Bedrock(
        boto3.client(
            "bedrock-runtime", region_name=region, config=aws_config.merge(Config(read_timeout=60))
        ),
    )
    models = bedrock_models()
    guardrails = Guardrails(
        boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
        )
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
    workflow = MarketDataWorkflow(
        athena=athena,
        glue=boto3.client("glue", region_name=region, config=aws_config),
        bedrock=bedrock,
        guardrails=guardrails,
        guardrail_threshold=float(os.environ.get("TUG_PROMPT_INJECTION_THRESHOLD", "0.6")),
        max_query_attempts=int(os.environ.get("TUG_MAX_QUERY_ATTEMPTS", "12")),
        max_python_sessions=int(os.environ.get("TUG_MAX_PYTHON_SESSIONS", "4")),
        max_model_turns=int(os.environ.get("TUG_MAX_MODEL_TURNS", "20")),
        tables=tables,
        logger=app.logger,
        interpreter=interpreter,
    )

    # Fewer than Gunicorn's request threads, so /ping is answered while Tug works.
    answer_workers = AnswerWorkers(max_workers=4)
    register_routes(app, answer=workflow.answer, answer_workers=answer_workers, models=models)
    return app
