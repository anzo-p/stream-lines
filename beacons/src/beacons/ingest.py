"""Ingestion workflow orchestration."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any, Protocol

from beacons.alphavantage import (
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
)
from beacons.companies import Company

logger = logging.getLogger(__name__)

REQUEST_DELAY_SECONDS = 15.0


class AlphaVantageSource(Protocol):
    """Alpha Vantage source surface needed by ingestion."""

    def fetch(self, function: AlphaVantageFunction, symbol: str) -> dict[str, Any]: ...


class JsonWriter(Protocol):
    """JSON storage surface needed by ingestion."""

    def write_json(self, key_parts: tuple[str, ...], payload: Mapping[str, Any]) -> str: ...


@dataclass(frozen=True)
class IngestedObject:
    """Stored object metadata."""

    ticker: str
    function: AlphaVantageFunction
    key: str


@dataclass(frozen=True)
class IngestResult:
    """What a run stored, and what it did not."""

    stored_objects: tuple[IngestedObject, ...]
    failed_tickers: tuple[str, ...]
    stopped_early: bool

    @property
    def is_complete(self) -> bool:
        return not self.failed_tickers and not self.stopped_early


def ingest_alphavantage_fundamentals(
    companies: Sequence[Company],
    functions: Sequence[AlphaVantageFunction],
    *,
    source: AlphaVantageSource,
    writer: JsonWriter,
    request_delay_seconds: float = REQUEST_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> IngestResult:
    """Fetch the given Alpha Vantage endpoints for each company and store each raw payload.

    A failed request is logged and skipped. The run stops once Alpha Vantage refuses all calls.
    """

    requests = tuple(product(companies, functions))
    stored_objects: list[IngestedObject] = []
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

        key = writer.write_json((function.value, f"{company.ticker}.json"), payload)
        stored_objects.append(IngestedObject(ticker=company.ticker, function=function, key=key))

    logger.info("Stored %d of %d files.", len(stored_objects), len(requests))
    if failed_tickers:
        logger.warning("Tickers with errors: %s", ", ".join(failed_tickers))
    return IngestResult(tuple(stored_objects), tuple(failed_tickers), stopped_early)
