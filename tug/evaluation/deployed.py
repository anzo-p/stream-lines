"""Runs this checkout of Tug in this process, with the settings of the deployed Tug."""

import json
import logging
import os
from collections.abc import Callable
from dataclasses import replace
from random import uniform
from time import sleep
from typing import Any, NamedTuple

import boto3
from flask.testing import FlaskClient

from tug.aws.live_settings import (
    LiveSettingsParameter,
    live_settings_environment,
    live_settings_from_env,
)
from tug.invocation import MODEL_CALL_COMPLETED
from tug.model_context.guidance import Guidance

RUNTIME = "tug_equity_research"
# Bedrock can stay busy for an hour, while Tug gives up on a busy model in about half a minute.
PAUSES_WHEN_BUSY_SECONDS = (60, 120, 240, 480, 900, 900, 900)


class Summaries(logging.Handler):
    """Tug's own summary of each request, by request id, with the lines of its model calls that
    Tug logs before it."""

    def __init__(self) -> None:
        super().__init__()
        self.by_request: dict[str, dict[str, Any]] = {}
        self._model_calls: dict[str, list[dict[str, Any]]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        line = json.loads(record.getMessage())
        request_id = line["request_id"]
        if line["event"] == MODEL_CALL_COMPLETED:
            self._model_calls.setdefault(request_id, []).append(line)
        else:
            self.by_request[request_id] = {
                **line,
                "model_calls": self._model_calls.pop(request_id, []),
            }


def use_deployed_settings() -> None:
    """Take the limits, workgroup and Python sandbox of the deployed Tug, if there is one.
    Variables already set here win. The models always come from this checkout."""
    os.environ.setdefault("AWS_REGION", boto3.session.Session().region_name or "")
    control = boto3.client("bedrock-agentcore-control")
    runtimes = control.get_paginator("list_agent_runtimes").paginate()
    runtime_id = next(
        (
            runtime["agentRuntimeId"]
            for page in runtimes
            for runtime in page["agentRuntimes"]
            if runtime["agentRuntimeName"] == RUNTIME
        ),
        None,
    )
    if runtime_id is None:
        return
    deployed = control.get_agent_runtime(agentRuntimeId=runtime_id)["environmentVariables"]
    for name, value in deployed.items():
        os.environ.setdefault(name, value)


def pin_guidance(guidance: Guidance) -> None:
    """Answer in this mode, whatever the live settings say. Their other values stay as they are
    now, as env variables, and Tug no longer reads the parameter, which would override them."""
    name = os.environ.pop("TUG_LIVE_SETTINGS_PARAMETER", None)
    client = boto3.client("ssm") if name else None
    live = LiveSettingsParameter(client, name, defaults=live_settings_from_env()).current()
    os.environ.update(live_settings_environment(replace(live, guidance=guidance)))


class TugReply(NamedTuple):
    request_id: str
    text: str | None
    failure: str | None


ReplyWithSummary = tuple[TugReply, dict[str, Any]]


def ask_again_while_busy(
    ask: Callable[[], ReplyWithSummary], name: str, wait: Callable[[float], None] = sleep
) -> ReplyWithSummary:
    """The first reply whose model was not busy, or the last one, with how many tries before it
    found the model busy. Each pause is longer than the last, and random, so that questions that
    found it busy together are not asked again together."""
    for busy_tries, longest in enumerate(PAUSES_WHEN_BUSY_SECONDS):
        reply, summary = ask()
        if summary["outcome"] != "model_busy":
            return reply, {**summary, "busy_tries": busy_tries}
        pause = uniform(longest / 2, longest)
        print(f"{name}: the model is busy, asking again in {pause / 60:.1f} min", flush=True)
        wait(pause)
    reply, summary = ask()
    return reply, {**summary, "busy_tries": len(PAUSES_WHEN_BUSY_SECONDS)}


def ask_tug(client: FlaskClient, question: dict[str, Any]) -> TugReply:
    """Asks Tug in this process and reads its whole answer, which also lets Tug finish and log it."""
    response = client.post("/invocations", json=question)
    request_id = response.headers["X-Request-ID"]
    if response.mimetype != "text/event-stream":
        return TugReply(request_id, None, response.get_json()["code"])
    text, failure = read_reply(response.get_data(as_text=True))
    return TugReply(request_id, text, failure)


def read_reply(body: str) -> tuple[str | None, str | None]:
    """The answer's text, or the code of the error that ended it, from Tug's events."""
    texts = []
    for block in filter(None, body.split("\n\n")):
        name_line, data_line = block.split("\n")
        name = name_line.removeprefix("event: ")
        data = json.loads(data_line.removeprefix("data: "))
        if name == "delta":
            texts.append(data["text"])
        elif name == "done":
            return "".join(texts), None
        elif name == "error":
            return None, data["code"]
    return None, "incomplete"
