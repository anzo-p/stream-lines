import json
from collections.abc import Callable, Iterator, Mapping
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

Message = tuple[dict[str, Any], int]  # The JSON body and its HTTP status.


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
        # AgentCore may end a session that stays "Healthy" for longer than its idle timeout.
        return {"status": "HealthyBusy" if answer_workers.busy else "Healthy"}

    def log_completion(invocation: Invocation, status: int) -> None:
        completions.info("%s", json.dumps(invocation.summary(status), separators=(",", ":")))

    @app.after_request
    def finish_invocation(response: Response) -> Response:
        invocation = g.get("invocation")
        if invocation is not None:
            response.headers["X-Request-ID"] = invocation.request_id
            if not response.is_streamed:  # A stream logs its completion when it ends.
                log_completion(invocation, response.status_code)
        return response

    @app.post("/invocations")
    def invoke() -> ResponseReturnValue:
        invocation = g.invocation = Invocation()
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
        messages = answer_messages(partial(answer, model=model), prompt, invocation)
        if payload.get("stream") is True:
            return Response(
                stream(messages, invocation),
                mimetype="text/event-stream",
                headers={"Cache-Control": "no-store"},
            )
        *_, (reply, status) = messages
        return reply, status

    def stream(messages: Iterator[Message], invocation: Invocation) -> Iterator[str]:
        status = 500
        try:
            for message, status in messages:
                yield f"data: {json.dumps(message)}\n\n"
        except GeneratorExit:
            invocation.outcome = "client_disconnected"
            invocation.stop()
            raise
        except Exception:
            status = 500
            app.logger.exception("Tug failed (request_id=%s)", invocation.request_id)
            yield f"data: {json.dumps({'error': 'Tug failed. Check its runtime logs.'})}\n\n"
        finally:
            log_completion(invocation, status)

    def answer_messages(
        answer: Callable[..., tuple[str, dict[str, Any]]], prompt: str, invocation: Invocation
    ) -> Iterator[Message]:
        """Yields progress updates, then the reply."""
        deadline = invocation.started_at + REQUEST_TIMEOUT
        try:
            running = answer_workers.start(answer, prompt, deadline, invocation)
            for update in running.progress():
                yield {"progress": update}, 200
            invocation.outcome, reply = running.result()
            yield reply, 200
        except ModelUnavailable as error:
            invocation.outcome = "model_unavailable"
            app.logger.warning(
                "Bedrock model unavailable (request_id=%s, code=%s)", invocation.request_id, error
            )
            yield {"code": "model_unavailable"}, 200
        except CatalogMismatch as error:
            invocation.outcome = "catalog_mismatch"
            app.logger.error(
                "Glue disagrees with the protocol (request_id=%s): %s", invocation.request_id, error
            )
            yield {"error": f"Glue disagrees with the protocol, so Tug stopped. {error}"}, 503
        except GuardrailUnavailable:
            invocation.outcome = "guardrail_unavailable"
            yield {"error": "Prompt screening is temporarily unavailable. Try again shortly."}, 503
        except RequestDeadlineExceeded:
            invocation.outcome = "timeout"
            timed_out = "The market-data request timed out. Try a more specific question."
            yield {"answer": timed_out, "query_ids": []}, 200
        except (BotoCoreError, ClientError) as error:
            invocation.outcome = "aws_error"
            code = type(error).__name__
            if isinstance(error, ClientError):
                code = error.response.get("Error", {}).get("Code", code)
            app.logger.error(
                "AWS call failed (request_id=%s, code=%s)", invocation.request_id, code
            )
            yield {"error": "An AWS call failed. Check the AgentCore runtime logs."}, 502
        finally:
            # A request can end before its answer: at the deadline, or when the caller leaves.
            invocation.stop()
