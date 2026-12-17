"""Asks this checkout of Tug each starter, with the deployed settings, and measures its work."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor

from evaluation.deployed import Summaries, use_deployed_settings
from tug.app import create_app

from .pool import Check, measured_level


def tug_check() -> Check:
    use_deployed_settings()
    if "TUG_ATHENA_WORKGROUP" not in os.environ:
        raise SystemExit(
            "Tug is not deployed, so set TUG_ATHENA_WORKGROUP, such as athenaWorkGroup"
        )
    max_sql = int(os.environ.get("TUG_MAX_QUERY_ATTEMPTS", "12"))
    max_turns = int(os.environ.get("TUG_MAX_MODEL_TURNS", "20"))
    summaries = Summaries()
    logging.getLogger("tug.invocations").addHandler(summaries)  # Also keeps Tug from printing them.
    app = create_app()

    def measure(text: str) -> str | None:
        response = app.test_client().post("/invocations", json={"prompt": text})
        summary = summaries.by_request[response.headers["X-Request-ID"]]
        return measured_level(summary, max_sql, max_turns)

    def check(texts: list[str]) -> dict[str, str | None]:
        with ThreadPoolExecutor(max_workers=3) as pool:
            return dict(zip(texts, pool.map(measure, texts)))

    return check
