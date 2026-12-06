import json
import os

import boto3
from botocore.config import Config
from flask import Flask

from .aws.athena import Athena
from .aws.bedrock import Bedrock, BedrockModel
from .aws.guardrails import Guardrails
from .deadline import AnswerWorkers
from .http.api import register_routes
from .models.semi_hourly_bar.bars import Bars
from .workflow import MarketDataWorkflow


def create_app():
    app = Flask(__name__)

    region = os.environ["AWS_REGION"]
    aws_config = Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2})
    athena = Athena(
        boto3.client("athena", region_name=region, config=aws_config),
        workgroup=os.environ["TUG_ATHENA_WORKGROUP"],
        logger=app.logger,
    )
    bars = Bars(
        athena,
        database=os.environ["TUG_ATHENA_DATABASE"],
        table=os.environ["TUG_ATHENA_TABLE"],
    )
    bedrock = Bedrock(
        boto3.client(
            "bedrock-runtime", region_name=region, config=aws_config.merge(Config(read_timeout=25))
        ),
    )
    models = {
        alias: BedrockModel(**config)
        for alias, config in json.loads(os.environ.get("TUG_BEDROCK_MODELS", "{}")).items()
    }
    models["default"] = BedrockModel(os.environ["BEDROCK_MODEL_ID"], temperature=0)
    guardrails = Guardrails(
        boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
        )
    )
    workflow = MarketDataWorkflow(
        glue=boto3.client("glue", region_name=region, config=aws_config),
        bedrock=bedrock,
        guardrails=guardrails,
        guardrail_threshold=float(os.environ.get("TUG_PROMPT_INJECTION_THRESHOLD", "0.6")),
        max_query_attempts=int(os.environ.get("TUG_MAX_QUERY_ATTEMPTS", "12")),
        max_model_turns=int(os.environ.get("TUG_MAX_MODEL_TURNS", "14")),
        bars=bars,
        logger=app.logger,
    )

    # Match the number of Gunicorn request threads and keep timed-out work bounded.
    answer_workers = AnswerWorkers(max_workers=4)
    register_routes(app, answer=workflow.answer, answer_workers=answer_workers, models=models)
    return app
