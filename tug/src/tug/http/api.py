import json
from functools import partial

from botocore.exceptions import BotoCoreError, ClientError
from flask import g, request

from ..aws.bedrock import ModelUnavailable
from ..aws.guardrails import GuardrailUnavailable
from ..deadline import REQUEST_TIMEOUT, RequestDeadlineExceeded
from ..invocation import Invocation, invocation_logger
from .validation import INVALID_PROMPT, MAX_BODY_BYTES, read_prompt


def register_routes(app, *, answer, answer_workers, models):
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
        payload = request.get_json(silent=True)
        prompt = read_prompt(payload)
        if prompt is None:
            return {"error": INVALID_PROMPT}, 400
        alias = payload.get("model")
        alias = "default" if alias is None else alias
        model = models.get(alias) if isinstance(alias, str) else None
        if model is None:
            invocation.outcome = "unsupported_model"
            # AgentCore wraps container errors in a generic RuntimeClientError.
            return {"code": "unsupported_model"}
        invocation.model_id = model.model_id
        try:
            invocation.outcome, reply = answer_workers.run(
                partial(answer, model=model), prompt, deadline, invocation
            )
            return reply
        except ModelUnavailable as error:
            invocation.outcome = "model_unavailable"
            app.logger.warning(
                "Bedrock model unavailable (request_id=%s, code=%s)", invocation.request_id, error
            )
            return {"code": "model_unavailable"}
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
            app.logger.error(
                "AWS call failed (request_id=%s, code=%s)", invocation.request_id, code
            )
            return {"error": "An AWS call failed. Check the AgentCore runtime logs."}, 502
