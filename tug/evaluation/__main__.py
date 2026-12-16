"""Run this checkout of Tug against the known answers: python -m evaluation --models nova sonnet"""

import argparse
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import boto3

from tug.app import bedrock_models, create_app
from tug.model_context.catalog import load_catalog

from .grading import problems
from .questions import QUESTIONS, Question
from .reference import known_answers

OUTPUT = Path(__file__).parent / "output"
RUNTIME = "tug_market_data"
TOKEN_KINDS = ("input", "cache_read", "cache_write", "output")
# Evaluated as this checkout has them in tug/models.json, not as they are deployed.
CHECKOUT_SETTINGS = {"TUG_BEDROCK_MODELS", "TUG_DEFAULT_MODEL"}


class _Summaries(logging.Handler):
    """Tug's own log line for each request, by request id."""

    def __init__(self) -> None:
        super().__init__()
        self.by_request: dict[str, dict[str, Any]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        summary = json.loads(record.getMessage())
        self.by_request[summary["request_id"]] = summary


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evaluation")
    parser.add_argument("--models", nargs="+", default=["default"], metavar="PROFILE")
    parser.add_argument("--questions", nargs="+", choices=[q.id for q in QUESTIONS], metavar="ID")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--answers-only", action="store_true", help="print the known answers")
    options = parser.parse_args()
    questions = [q for q in QUESTIONS if not options.questions or q.id in options.questions]

    expected = known_answers(
        questions, load_catalog(), boto3.client("glue"), boto3.client("s3"), OUTPUT / "parquet"
    )
    if options.answers_only:
        for question in questions:
            print(f"{question.id}: {expected[question.id] or 'no data'}")
        return

    _use_deployed_settings()
    if "TUG_ATHENA_WORKGROUP" not in os.environ:
        parser.error("Tug is not deployed, so set TUG_ATHENA_WORKGROUP, such as athenaWorkGroup")
    if "TUG_CODE_INTERPRETER_ID" not in os.environ:
        print("Python is off, because its sandbox comes with the deployed Tug.\n")
    profiles = set(bedrock_models())
    if unknown := set(options.models) - profiles:
        parser.error(f"unknown models {sorted(unknown)}, choose from {sorted(profiles)}")

    summaries = _Summaries()
    completions = logging.getLogger("tug.invocations")
    completions.addHandler(summaries)  # Also keeps Tug from printing these lines.
    app = create_app()
    athena = boto3.client("athena")

    def ask(model: str, question: Question) -> dict[str, Any]:
        response = app.test_client().post(
            "/invocations", json={"model": model, "prompt": question.prompt}
        )
        reply = response.get_json()
        summary = summaries.by_request[response.headers["X-Request-ID"]]
        answer = reply.get("answer")
        wrong = (
            problems(answer, expected[question.id])
            if answer is not None
            else [str(reply.get("code") or reply.get("error"))]
        )
        return {
            "model": model,
            "question": question.id,
            "problems": wrong,
            "expected": expected[question.id],
            "answer": answer,
            "sql": [_sql(athena, query_id) for query_id in summary["query_ids"]],
            **summary,
        }

    results = []
    for model in options.models:
        with ThreadPoolExecutor(max_workers=3) as pool:
            answered = list(pool.map(partial(ask, model), questions * options.repeat))
        results.extend(answered)
        for result in answered:
            print(
                f"{_verdict(result)} {model:8} {result['question']:22} "
                f"{result['elapsed_ms'] / 1000:5.1f}s {result['sql_query_attempts']} sql "
                f"{sum(_tokens(result).values()):>8,} tokens  "
                f"{'; '.join(result['problems'] + result['limits_reached'])}"
            )
        replies = [result for result in answered if result["answer"] is not None]
        right = sum(not result["problems"] for result in replies)
        print(f"{model}: {right} of {len(replies)} right, {len(answered) - len(replies)} failed")
        totals = {kind: sum(_tokens(result)[kind] for result in answered) for kind in TOKEN_KINDS}
        print(
            f"{model} tokens: " + ", ".join(f"{count:,} {kind}" for kind, count in totals.items())
        )
        print()

    file = OUTPUT / f"{datetime.now():%Y-%m-%dT%H%M%S}.json"
    file.write_text(json.dumps(results, indent=2))
    print(f"Answers: {file}")


def _tokens(result: dict[str, Any]) -> dict[str, int]:
    return {kind: result[f"bedrock_{kind}_tokens"] for kind in TOKEN_KINDS}


def _verdict(result: dict[str, Any]) -> str:
    if result["answer"] is None:
        return "ERR "
    return "FAIL" if result["problems"] else "ok  "


def _sql(athena: Any, query_id: str) -> str:
    return athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]["Query"]


def _use_deployed_settings() -> None:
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
        if name not in CHECKOUT_SETTINGS:
            os.environ.setdefault(name, value)


if __name__ == "__main__":
    main()
