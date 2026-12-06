import json

from botocore.exceptions import BotoCoreError, ClientError
from flask import g, request

from ..aws.guardrails import GuardrailUnavailable
from ..deadline import REQUEST_TIMEOUT, RequestDeadlineExceeded
from ..invocation import Invocation, invocation_logger
from .validation import INVALID_PROMPT, MAX_BODY_BYTES, read_prompt


def register_routes(app, *, answer, answer_workers):
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    completions = invocation_logger()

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
        prompt = read_prompt(request)
        if prompt is None:
            return {"error": INVALID_PROMPT}, 400
        try:
            invocation.outcome, reply = answer_workers.run(answer, prompt, deadline, invocation)
            return reply
        except GuardrailUnavailable:
            invocation.outcome = "guardrail_unavailable"
            return {"error": "Prompt screening is temporarily unavailable. Try again shortly."}, 503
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
