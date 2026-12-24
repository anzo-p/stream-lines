"""Ingestion workflow orchestration."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import NamedTuple

from beacons.alphavantage import (
    AlphaVantageClient,
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
    newest_report_lacks_currency,
)
from beacons.companies import Company
from beacons.storage import RawReplies

logger = logging.getLogger(__name__)

REQUEST_DELAY_SECONDS = 15.0

# Sorts a statement that was never fetched before all others.
NEVER = datetime.min.replace(tzinfo=UTC)

# Alpha Vantage fills in a new report over days, so a statement with an incomplete one is fetched
# again sooner than the rest, but not every day.
INCOMPLETE_FETCHED_AGAIN_AFTER = timedelta(days=7)


class StatementRequest(NamedTuple):
    """One statement of one company, which takes one call."""

    company: Company
    function: AlphaVantageFunction


@dataclass(frozen=True)
class IngestResult:
    """What a run could not fetch."""

    failed_tickers: tuple[str, ...]
    stopped_early: bool

    @property
    def is_complete(self) -> bool:
        return not self.failed_tickers and not self.stopped_early


def request_all(
    companies: Iterable[Company], functions: Iterable[AlphaVantageFunction]
) -> list[StatementRequest]:
    """Request every statement, keeping those of one company together."""

    return [StatementRequest(*pair) for pair in product(companies, functions)]


def request_most_needed(
    companies: Sequence[Company],
    functions: Sequence[AlphaVantageFunction],
    replies: RawReplies,
    count: int,
    now: datetime | None = None,
) -> list[StatementRequest]:
    """Request the statements that were never fetched, then those whose newest report lacked its
    currency a week ago or longer, then those fetched longest ago.

    The companies that miss statements come in random order, so that none always waits for others.
    """

    stored_at = {function: replies.stored_at(function) for function in functions}

    def last_fetched(request: StatementRequest) -> datetime:
        return stored_at[request.function].get(request.company.ticker, NEVER)

    fetched_before = (now or datetime.now(UTC)) - INCOMPLETE_FETCHED_AGAIN_AFTER
    incomplete = {
        request
        for request in request_all(companies, functions)
        if NEVER < last_fetched(request) <= fetched_before
        and newest_report_lacks_currency(replies.read(request.function, request.company.ticker))
    }

    def order(request: StatementRequest) -> tuple[bool, bool, datetime]:
        fetched = last_fetched(request)
        return fetched != NEVER, request not in incomplete, fetched

    shuffled = random.sample(companies, k=len(companies))
    requests = sorted(request_all(shuffled, functions), key=order)
    missing_count = sum(last_fetched(request) == NEVER for request in requests)
    logger.info("%d of %d statements were never fetched.", missing_count, len(requests))
    logger.info(
        "%d statements had a newest report without currency %d days ago or longer.",
        len(incomplete),
        INCOMPLETE_FETCHED_AGAIN_AFTER.days,
    )
    return requests[:count]


def ingest_alphavantage_fundamentals(
    requests: Sequence[StatementRequest],
    *,
    source: AlphaVantageClient,
    replies: RawReplies,
    request_delay_seconds: float = REQUEST_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> IngestResult:
    """Fetch the requested statements in order and store each raw payload.

    A failed request is logged and skipped. The run stops once Alpha Vantage refuses all calls.
    """

    stored_count = 0
    failed_tickers: list[str] = []
    stopped_early = False

    for index, (company, function) in enumerate(requests):
        if index > 0:
            sleep(request_delay_seconds)

        try:
            payload = source.fetch(function, company.alphavantage_symbol)
        except AlphaVantageRefusedError as error:
            logger.error("Stopping at %s: %s", company.ticker, error)
            stopped_early = True
            break
        except AlphaVantageError as error:
            logger.error("%s: %s", company.ticker, error)
            if company.ticker not in failed_tickers:
                failed_tickers.append(company.ticker)
            continue

        replies.write(function, company.ticker, payload)
        stored_count += 1
        logger.info(
            "Stored %s %s, call %d of %d.", company.ticker, function.value, index + 1, len(requests)
        )

    logger.info("Stored %d of %d files.", stored_count, len(requests))
    if failed_tickers:
        logger.warning("Tickers with errors: %s", ", ".join(failed_tickers))
    return IngestResult(tuple(failed_tickers), stopped_early)
