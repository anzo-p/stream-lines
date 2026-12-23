"""Run this checkout of Tug against the known answers: python -m evaluation --models nova sonnet

--descriptions human formal runs each model with both description styles, to compare them."""

import argparse
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, get_args

import boto3
from flask import Flask

from tug.app import create_app
from tug.aws.live_settings import live_settings_from_env
from tug.model_context.catalog import DescriptionStyle, load_catalog
from tug.models import bedrock_models

from .deployed import (
    ReplyWithSummary,
    Summaries,
    ask_again_while_busy,
    ask_tug,
    use_deployed_settings,
)
from .grading import problems
from .questions import QUESTIONS, Question
from .reference import known_answers

OUTPUT = Path(__file__).parent / "output"
TOKEN_KINDS = ("input", "cache_read", "cache_write", "output")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evaluation")
    parser.add_argument("--models", nargs="+", default=["default"], metavar="PROFILE")
    parser.add_argument("--questions", nargs="+", choices=[q.id for q in QUESTIONS], metavar="ID")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--descriptions",
        nargs="+",
        choices=get_args(DescriptionStyle),
        help="description styles to run; without it, the deployed Tug's live settings decide",
    )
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

    use_deployed_settings()
    if "TUG_ATHENA_WORKGROUP" not in os.environ:
        parser.error("Tug is not deployed, so set TUG_ATHENA_WORKGROUP, such as athenaWorkGroup")
    if "TUG_CODE_INTERPRETER_ID" not in os.environ:
        print("Python is off, because its sandbox comes with the deployed Tug.\n")
    profiles = set(bedrock_models())
    if unknown := set(options.models) - profiles:
        parser.error(f"unknown models {sorted(unknown)}, choose from {sorted(profiles)}")

    summaries = Summaries()
    completions = logging.getLogger("tug.invocations")
    completions.addHandler(summaries)  # Also keeps Tug from printing these lines.
    styles: list[DescriptionStyle | None] = options.descriptions or [None]
    apps: dict[DescriptionStyle | None, Flask] = {
        style: create_app(
            None if style is None else replace(live_settings_from_env(), data_descriptions=style)
        )
        for style in styles
    }
    athena = boto3.client("athena")

    def ask(app: Flask, model: str, question: Question) -> dict[str, Any]:
        def ask_once() -> ReplyWithSummary:
            reply = ask_tug(app.test_client(), {"model": model, "prompt": question.prompt})
            return reply, summaries.by_request[reply.request_id]

        reply, summary = ask_again_while_busy(ask_once, f"{model} {question.id}")
        answer = reply.text
        wrong = (
            problems(answer, expected[question.id]) if answer is not None else [str(reply.failure)]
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
        for style, app in apps.items():
            run = model if style is None else f"{model} {style}"
            with ThreadPoolExecutor(max_workers=3) as pool:
                answered = list(pool.map(partial(ask, app, model), questions * options.repeat))
            results.extend(answered)
            for result in answered:
                print(
                    f"{_verdict(result)} {run:15} {result['question']:22} "
                    f"{result['elapsed_ms'] / 1000:5.1f}s {result['sql_query_attempts']} sql "
                    f"{sum(_tokens(result).values()):>8,} tokens  "
                    f"{'; '.join(result['problems'] + result['limits_reached'])}"
                )
            replies = [result for result in answered if result["answer"] is not None]
            right = sum(not result["problems"] for result in replies)
            print(f"{run}: {right} of {len(replies)} right, {len(answered) - len(replies)} failed")
            totals = {
                kind: sum(_tokens(result)[kind] for result in answered) for kind in TOKEN_KINDS
            }
            print(
                f"{run} tokens: " + ", ".join(f"{count:,} {kind}" for kind, count in totals.items())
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


if __name__ == "__main__":
    main()
