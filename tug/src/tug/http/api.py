import json
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, Response, g, request
from flask.typing import ResponseReturnValue

from ..aws.bedrock import BedrockModel, ModelUnavailable
from ..aws.guardrails import GuardrailUnavailable
from ..deadline import REQUEST_TIMEOUT, AnswerWorkers, RequestDeadlineExceeded
from ..invocation import Invocation, invocation_logger
from ..model_context.publication import CatalogMismatch
from .validation import INVALID_PROMPT, MAX_BODY_BYTES, read_prompt


def register_routes(
    app: Flask,
    *,
    answer: Callable[..., tuple[str, dict[str, Any]]],
    answer_workers: AnswerWorkers,
    models: Mapping[str, BedrockModel],
) -> None:
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    completions = invocation_logger()

    @app.get("/ping")
    def ping() -> dict[str, str]:
        return {"status": "Healthy"}

    @app.after_request
    def log_invocation(response: Response) -> Response:
        invocation = g.get("invocation")
        if invocation is not None:
            response.headers["X-Request-ID"] = invocation.request_id
            summary = invocation.summary(response.status_code)
            completions.info("%s", json.dumps(summary, separators=(",", ":")))
        return response

    @app.post("/invocations")
    def invoke() -> ResponseReturnValue:
        invocation = g.invocation = Invocation()
        deadline = invocation.started_at + REQUEST_TIMEOUT
        payload = request.get_json(silent=True)
        prompt = read_prompt(payload)
        if prompt is None or not isinstance(payload, dict):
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
        except CatalogMismatch as error:
            invocation.outcome = "catalog_mismatch"
            app.logger.error(
                "Glue disagrees with the protocol (request_id=%s): %s", invocation.request_id, error
            )
            return {"error": f"Glue disagrees with the protocol, so Tug stopped. {error}"}, 503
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
