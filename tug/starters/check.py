"""Asks this checkout of Tug each starter, with the deployed settings, and measures its work."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor

from evaluation.deployed import Summaries, ask_tug, use_deployed_settings
from tug.app import create_app
from tug.aws.live_settings import live_settings_from_env

from .pool import Check, measured_level


def tug_check() -> Check:
    use_deployed_settings()
    if "TUG_ATHENA_WORKGROUP" not in os.environ:
        raise SystemExit(
            "Tug is not deployed, so set TUG_ATHENA_WORKGROUP, such as athenaWorkGroup"
        )
    settings = live_settings_from_env()
    max_sql, max_turns = settings.max_query_attempts, settings.max_model_turns
    summaries = Summaries()
    logging.getLogger("tug.invocations").addHandler(summaries)  # Also keeps Tug from printing them.
    app = create_app()

    def measure(text: str) -> str | None:
        reply = ask_tug(app.test_client(), {"prompt": text})
        summary = summaries.by_request[reply.request_id]
        return measured_level(summary, max_sql, max_turns)

    def check(texts: list[str]) -> dict[str, str | None]:
        with ThreadPoolExecutor(max_workers=3) as pool:
            return dict(zip(texts, pool.map(measure, texts)))

    return check
