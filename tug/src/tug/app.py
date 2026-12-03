import json
import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, g, request

from .athena import AthenaBars
from .deadline import AnswerWorkers, REQUEST_TIMEOUT, RequestDeadlineExceeded
from .invocation import Invocation, invocation_logger
from .market_data import MarketData


def create_app():
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16_384
    completions = invocation_logger()

    region = os.environ["AWS_REGION"]
    aws_config = Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2})
    bars = AthenaBars(
        boto3.client("athena", region_name=region, config=aws_config),
        database=os.environ["TUG_ATHENA_DATABASE"],
        table=os.environ["TUG_ATHENA_TABLE"],
        workgroup=os.environ["TUG_ATHENA_WORKGROUP"],
        logger=app.logger,
    )
    market_data = MarketData(
        glue=boto3.client("glue", region_name=region, config=aws_config),
        bedrock=boto3.client(
            "bedrock-runtime", region_name=region, config=aws_config.merge(Config(read_timeout=25))
        ),
        bars=bars,
        model_id=os.environ["BEDROCK_MODEL_ID"],
        logger=app.logger,
    )

    # Match the number of Gunicorn request threads and keep timed-out work bounded.
    answer_workers = AnswerWorkers(max_workers=4)

    @app.get("/ping")
    def ping():
        return {"status": "Healthy"}

    @app.after_request
    def log_invocation(response):
        invocation = g.get("invocation")
        if invocation is not None:
            response.headers["X-Request-ID"] = invocation.request_id
            summary = invocation.summary(response.status_code)
            completions.info("%s", json.dumps(summary, separators=(",", ":")))
        return response

    @app.post("/invocations")
    def invoke():
        invocation = g.invocation = Invocation()
        deadline = invocation.started_at + REQUEST_TIMEOUT
        payload = request.get_json(silent=True)
        prompt = payload.get("prompt") if isinstance(payload, dict) else None
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
            return {"error": "Send a nonempty prompt of at most 4,000 characters."}, 400
        try:
            invocation.outcome, reply = answer_workers.run(
                market_data.answer, prompt, deadline, invocation
            )
            return reply
        except RequestDeadlineExceeded:
            invocation.outcome = "timeout"
            return {
                "answer": "The market-data request timed out. Try a more specific question.",
                "query_ids": [],
            }
        except (BotoCoreError, ClientError) as error:
            invocation.outcome = "aws_error"
            code = type(error).__name__
            if isinstance(error, ClientError):
                code = error.response.get("Error", {}).get("Code", code)
            app.logger.error("AWS call failed (request_id=%s, code=%s)", invocation.request_id, code)
            return {"error": "An AWS call failed. Check the AgentCore runtime logs."}, 502

    return app
