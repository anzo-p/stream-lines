import json
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from typing import Any, NamedTuple

from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, Response, g, request
from flask.typing import ResponseReturnValue

from ..aws.bedrock import BedrockModel, ModelUnavailable
from ..aws.guardrails import GuardrailUnavailable
from ..deadline import REQUEST_TIMEOUT, AnswerWorkers, RequestDeadlineExceeded
from ..invocation import Invocation, invocation_logger
from ..model_context.publication import CatalogMismatch
from .validation import INVALID_PROMPT, MAX_BODY_BYTES, read_prompt


class Event(NamedTuple):
    """One event of protocol/conversations/reply-events.v1.schema.json."""

    name: str
    data: dict[str, Any]
    status: int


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
            return {"code": "invalid_prompt", "message": INVALID_PROMPT}, 400
        alias = payload.get("model")
        alias = "default" if alias is None else alias
        model = models.get(alias) if isinstance(alias, str) else None
        events: Iterator[Event]
        if model is None:
            invocation.outcome = "unsupported_model"
            unsupported = "Tug does not offer that model."
            events = iter([failed("unsupported_model", unsupported, 400)])
        else:
            invocation.model_id = model.model_id
            events = answer_events(partial(answer, model=model), prompt, invocation)
        if payload.get("stream") is True:
            return Response(
                stream(events, invocation),
                mimetype="text/event-stream",
                headers={"Cache-Control": "no-store"},
            )
        return whole_reply(events)

    def stream(events: Iterator[Event], invocation: Invocation) -> Iterator[str]:
        status = 500
        try:
            for name, data, status in events:
                yield server_sent(name, data)
        except GeneratorExit:
            invocation.outcome = "client_disconnected"
            invocation.stop()
            raise
        except Exception:
            status = 500
            app.logger.exception("Tug failed (request_id=%s)", invocation.request_id)
            name, data, _ = failed("tug_failed", "Tug failed. Check its runtime logs.", status)
            yield server_sent(name, data)
        finally:
            log_completion(invocation, status)

    def answer_events(
        answer: Callable[..., tuple[str, dict[str, Any]]], prompt: str, invocation: Invocation
    ) -> Iterator[Event]:
        """Yields progress updates, then the answer and done, or an error."""
        deadline = invocation.started_at + REQUEST_TIMEOUT
        try:
            running = answer_workers.start(answer, prompt, deadline, invocation)
            for update in running.progress():
                yield Event("progress", {"message": update}, 200)
            invocation.outcome, reply = running.result()
            yield from answered(reply)
        except ModelUnavailable as error:
            invocation.outcome = "model_unavailable"
            app.logger.warning(
                "Bedrock model unavailable (request_id=%s, code=%s)", invocation.request_id, error
            )
            unavailable = "Tug cannot use the model right now."
            yield failed("model_unavailable", unavailable, 503)
        except CatalogMismatch as error:
            invocation.outcome = "catalog_mismatch"
            app.logger.error(
                "Glue disagrees with the protocol (request_id=%s): %s", invocation.request_id, error
            )
            mismatch = f"Glue disagrees with the protocol, so Tug stopped. {error}"
            yield failed("catalog_mismatch", mismatch, 503)
        except GuardrailUnavailable:
            invocation.outcome = "guardrail_unavailable"
            screening = "Prompt screening is temporarily unavailable. Try again shortly."
            yield failed("guardrail_unavailable", screening, 503)
        except RequestDeadlineExceeded:
            invocation.outcome = "timeout"
            timed_out = "The market-data request timed out. Try a more specific question."
            yield from answered({"answer": timed_out, "query_ids": []})
        except (BotoCoreError, ClientError) as error:
            invocation.outcome = "aws_error"
            code = type(error).__name__
            if isinstance(error, ClientError):
                code = error.response.get("Error", {}).get("Code", code)
            app.logger.error(
                "AWS call failed (request_id=%s, code=%s)", invocation.request_id, code
            )
            yield failed("aws_error", "An AWS call failed. Check the AgentCore runtime logs.", 502)
        finally:
            # A request can end before its answer: at the deadline, or when the caller leaves.
            invocation.stop()


def failed(code: str, message: str, status: int) -> Event:
    return Event("error", {"code": code, "message": message}, status)


def answered(reply: dict[str, Any]) -> Iterator[Event]:
    """The workflow's reply as the answer's text, then done."""
    yield Event("delta", {"text": reply["answer"]}, 200)
    yield Event("done", {"query_ids": reply["query_ids"]}, 200)


def server_sent(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def whole_reply(events: Iterator[Event]) -> tuple[dict[str, Any], int]:
    """The reply as one JSON object, for a request that does not stream."""
    texts: list[str] = []
    reply: tuple[dict[str, Any], int] | None = None
    for name, data, status in events:
        if name == "delta":
            texts.append(data["text"])
        elif name == "done":
            reply = {"text": "".join(texts), **data}, status
        elif name == "error":
            reply = data, status
    if reply is None:
        raise RuntimeError("Tug's answer ended without done or an error.")
    return reply
