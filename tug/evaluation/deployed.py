"""Runs this checkout of Tug in this process, with the settings of the deployed Tug."""

import json
import logging
import os
from typing import Any

import boto3

RUNTIME = "tug_market_data"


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
