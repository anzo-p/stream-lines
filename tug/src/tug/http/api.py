import json
from collections.abc import Callable, Iterator, Mapping
from functools import partial
from typing import Any, NamedTuple

from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, Response, g, request
from flask.typing import ResponseReturnValue

from ..aws.bedrock import BedrockModel, ModelBusy, ModelUnavailable
from ..aws.errors import aws_error_details
from ..aws.guardrails import GuardrailUnavailable
from ..conversation import FailureCode
from ..invocation import (
    QUESTION_HELPER_TIMEOUT,
    Invocation,
    RequestDeadlineExceeded,
    RequestStopped,
    log_event,
)
from ..model_context.publication import CatalogMismatch
from ..question_helper import QuestionHelper
from ..work import AnswerWorkers, StoppableAnswers
from .validation import (
    INVALID_ACTOR_ID,
    INVALID_GUIDANCE,
    INVALID_PROMPT,
    INVALID_QUESTION_ID,
    INVALID_TURNS,
    MAX_BODY_BYTES,
    is_actor_id,
    is_uuid,
    read_guidance,
    read_text,
    read_turns,
)


class Event(NamedTuple):
    """One event of protocol/conversations/reply-stream.v1.schema.json."""

    name: str
    data: dict[str, Any]
    status: int


def register_routes(
    app: Flask,
    *,
    answer: Callable[..., tuple[str, str]],
    answer_workers: AnswerWorkers,
    models: Mapping[str, BedrockModel],
    question_helper: QuestionHelper,
) -> None:
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    stoppable_answers = StoppableAnswers()

    @app.get("/ping")
    def ping() -> dict[str, str]:
        # AgentCore may end a session that stays "Healthy" for longer than its idle timeout.
        return {"status": "HealthyBusy" if answer_workers.busy else "Healthy"}

    def log_completion(invocation: Invocation, status: int) -> None:
        for line in invocation.model_call_lines():
            log_event(line)
        log_event(invocation.summary(status))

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
        if isinstance(payload, dict) and "stop" in payload:
            return stop_answer(payload, invocation)
        if isinstance(payload, dict) and "draft" in payload:
            draft = read_text(payload, "draft")
            if draft is None:
                return {"code": "invalid_prompt", "message": INVALID_PROMPT}, 400
            return suggest_questions(draft, invocation)
        prompt = read_text(
            payload,
            "prompt",
            beside=frozenset({"model", "guidance", "turns", "actorId", "questionId"}),
        )
        if prompt is None or not isinstance(payload, dict):
            return {"code": "invalid_prompt", "message": INVALID_PROMPT}, 400
        turns = read_turns(payload.get("turns", []), prompt)
        if turns is None:
            return {"code": "invalid_prompt", "message": INVALID_TURNS}, 400
        actor_id = payload.get("actorId")
        if "actorId" in payload and not is_actor_id(actor_id):
            return {"code": "invalid_prompt", "message": INVALID_ACTOR_ID}, 400
        question_id = payload.get("questionId")
        if "questionId" in payload and not is_uuid(question_id):
            return {"code": "invalid_prompt", "message": INVALID_QUESTION_ID}, 400
        guidance = read_guidance(payload["guidance"]) if "guidance" in payload else None
        if "guidance" in payload and guidance is None:
            return {"code": "invalid_prompt", "message": INVALID_GUIDANCE}, 400
        invocation.earlier_turns = len(turns)
        alias = payload.get("model")
        alias = "default" if alias is None else alias
        model = models.get(alias) if isinstance(alias, str) else None
        events: Iterator[Event]
        if model is None:
            invocation.outcome = "unsupported_model"
            unsupported = "Tug does not offer that model."
            events = iter([failed(FailureCode.UNSUPPORTED_MODEL, unsupported, 400)])
        else:
            invocation.model_id = model.model_id
            answer_as_user = partial(
                answer, model=model, turns=turns, actor_id=actor_id, guidance=guidance
            )
            events = answer_events(answer_as_user, prompt, question_id, invocation)
        return Response(
            stream(events, invocation),
            mimetype="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    def stop_answer(payload: dict[str, Any], invocation: Invocation) -> ResponseReturnValue:
        question_id = payload["stop"]
        if len(payload) > 1 or not is_uuid(question_id):
            return {"code": "invalid_prompt", "message": INVALID_QUESTION_ID}, 400
        stopped = stoppable_answers.stop(question_id)
        invocation.outcome = "stopped_an_answer" if stopped else "nothing_to_stop"
        return {"stopped": stopped}

    def suggest_questions(draft: str, invocation: Invocation) -> ResponseReturnValue:
        """The suggestions as one JSON object, or a failure as an error with its status."""
        invocation.model_id = question_helper.model.model_id
        invocation.deadline = invocation.started_at + QUESTION_HELPER_TIMEOUT
        try:
            running = answer_workers.start(question_helper.suggest, draft, invocation)
            for _ in running.updates():
                pass
            invocation.outcome, suggestions = running.result()
        except RequestDeadlineExceeded:
            invocation.outcome = "timeout"
            return refusal(failed("timeout", "Suggesting took too long. Try again.", 504))
        except Exception as error:
            failure = known_failure(error, invocation)
            if failure is None:
                raise
            return refusal(failure)
        finally:
            invocation.stop()
        if suggestions is None:
            unreadable = "The model's suggestions could not be read. Try again."
            return refusal(failed("unreadable_suggestions", unreadable, 502))
        return suggestions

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
            name, data, _ = failed(
                "equity_research_failed", "Tug failed. Check its runtime logs.", status
            )
            yield server_sent(name, data)
        finally:
            log_completion(invocation, status)

    def answer_events(
        answer: Callable[..., tuple[str, str]],
        prompt: str,
        question_id: str | None,
        invocation: Invocation,
    ) -> Iterator[Event]:
        """Yields the mode and progress updates, then the answer and done, or an error."""
        stoppable_answers.add(question_id, invocation)
        try:
            running = answer_workers.start(answer, prompt, invocation)
            for update in running.updates():
                yield Event(update.event, update.data, 200)
            invocation.outcome, answer_text = running.result()
            yield from answered(answer_text)
        except RequestDeadlineExceeded:
            invocation.outcome = "timeout"
            timed_out = "The equity research request timed out. Try a more specific question."
            yield from answered(timed_out)
        except RequestStopped:
            invocation.outcome = "stopped"
            yield failed(FailureCode.STOPPED, "The answer was stopped.", 200)
        except Exception as error:
            failure = known_failure(error, invocation)
            if failure is None:
                raise
            yield failure
        finally:
            stoppable_answers.discard(question_id, invocation)
            # A request can end before its answer: at the deadline, or when the caller leaves.
            invocation.stop()

    def known_failure(error: Exception, invocation: Invocation) -> Event | None:
        """The error event of a failure Tug expects, or None for any other."""
        if isinstance(error, ModelBusy):
            invocation.outcome = "model_busy"
            app.logger.warning(
                "Bedrock model busy (request_id=%s, error=%s)", invocation.request_id, error
            )
            busy = "The model is busy. Try again shortly or choose another model."
            return failed(FailureCode.MODEL_UNAVAILABLE, busy, 503)
        if isinstance(error, ModelUnavailable):
            invocation.outcome = "model_unavailable"
            app.logger.warning(
                "Bedrock model unavailable (request_id=%s, error=%s)", invocation.request_id, error
            )
            return failed(FailureCode.MODEL_UNAVAILABLE, "Tug cannot use the model right now.", 503)
        if isinstance(error, CatalogMismatch):
            invocation.outcome = "catalog_mismatch"
            app.logger.error(
                "Glue disagrees with the protocol (request_id=%s): %s", invocation.request_id, error
            )
            mismatch = f"Glue disagrees with the protocol, so Tug stopped. {error}"
            return failed("catalog_mismatch", mismatch, 503)
        if isinstance(error, GuardrailUnavailable):
            invocation.outcome = "guardrail_unavailable"
            screening = "Prompt screening is temporarily unavailable. Try again shortly."
            return failed("guardrail_unavailable", screening, 503)
        if isinstance(error, (BotoCoreError, ClientError)):
            invocation.outcome = "aws_error"
            app.logger.error(
                "AWS call failed (request_id=%s, error=%s)",
                invocation.request_id,
                aws_error_details(error),
            )
            return failed("aws_error", "An AWS call failed. Check the AgentCore runtime logs.", 502)
        return None


def failed(code: str, message: str, status: int) -> Event:
    return Event("error", {"code": code, "message": message}, status)


def refusal(error: Event) -> tuple[dict[str, Any], int]:
    """An error event as a JSON reply of its own, with its status."""
    return error.data, error.status


def answered(text: str) -> Iterator[Event]:
    """The answer's text, then done."""
    yield Event("delta", {"text": text}, 200)
    yield Event("done", {}, 200)


def server_sent(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"
