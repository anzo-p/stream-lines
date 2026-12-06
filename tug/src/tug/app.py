import os

import boto3
from botocore.config import Config
from flask import Flask

from .aws.athena import Athena
from .aws.bedrock import Bedrock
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
        model_id=os.environ["BEDROCK_MODEL_ID"],
    )
    guardrails = Guardrails(boto3.client(
        "bedrock-runtime",
        region_name=region,
        config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
    ))
    workflow = MarketDataWorkflow(
        glue=boto3.client("glue", region_name=region, config=aws_config),
        bedrock=bedrock,
        guardrails=guardrails,
        guardrail_threshold=float(os.environ.get("TUG_PROMPT_INJECTION_THRESHOLD", "0.6")),
        bars=bars,
        logger=app.logger,
    )

    # Match the number of Gunicorn request threads and keep timed-out work bounded.
    answer_workers = AnswerWorkers(max_workers=4)
    register_routes(app, answer=workflow.answer, answer_workers=answer_workers)
    return app
