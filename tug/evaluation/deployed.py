"""Runs this checkout of Tug in this process, with the settings of the deployed Tug."""

import json
import logging
import os
from typing import Any, NamedTuple

import boto3
from flask.testing import FlaskClient

RUNTIME = "tug_equity_research"


class Summaries(logging.Handler):
    """Tug's own log line for each request, by request id."""

    def __init__(self) -> None:
        super().__init__()
        self.by_request: dict[str, dict[str, Any]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        summary = json.loads(record.getMessage())
        self.by_request[summary["request_id"]] = summary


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


class TugReply(NamedTuple):
    request_id: str
    text: str | None
    failure: str | None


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
