"""Ingestion workflow orchestration."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from beacons.alphavantage import AlphaVantageFunction
from beacons.companies import Company
from beacons.config import AppConfig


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


def ingest_alphavantage_fundamentals(
    config: AppConfig,
    companies: Sequence[Company],
    *,
    source: AlphaVantageSource,
    writer: JsonWriter,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[IngestedObject, ...]:
    """Fetch Alpha Vantage fundamentals of each company and store each raw payload."""

    stored_objects: list[IngestedObject] = []
    functions = tuple(AlphaVantageFunction)
    request_count = 0

    for company in companies:
        for function in functions:
            if request_count > 0 and config.alphavantage.request_delay_seconds > 0:
                sleep(config.alphavantage.request_delay_seconds)

            payload = source.fetch(function, company.alphavantage_symbol)
            key = writer.write_json((function.value, f"{company.ticker}.json"), payload)
            stored_objects.append(IngestedObject(ticker=company.ticker, function=function, key=key))
            request_count += 1

    return tuple(stored_objects)
