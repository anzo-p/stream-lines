"""Ingestion workflow orchestration."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from beacons.alphavantage import AlphaVantageFunction
from beacons.config import AppConfig


class AlphaVantageSource(Protocol):
    """Alpha Vantage source surface needed by ingestion."""

    def fetch(self, function: AlphaVantageFunction, ticker: str) -> dict[str, Any]: ...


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
    *,
    source: AlphaVantageSource,
    writer: JsonWriter,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[IngestedObject, ...]:
    """Fetch configured Alpha Vantage fundamentals and store each raw payload."""

    stored_objects: list[IngestedObject] = []
    functions = tuple(AlphaVantageFunction)
    request_count = 0

    for ticker in config.tickers:
        for function in functions:
            if request_count > 0 and config.alphavantage.request_delay_seconds > 0:
                sleep(config.alphavantage.request_delay_seconds)

            payload = source.fetch(function, ticker)
            key = writer.write_json((function.value, f"{ticker}.json"), payload)
            stored_objects.append(IngestedObject(ticker=ticker, function=function, key=key))
            request_count += 1

    return tuple(stored_objects)
