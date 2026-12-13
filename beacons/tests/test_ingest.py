from collections.abc import Mapping
from typing import Any

import pytest

from beacons.alphavantage import (
    AlphaVantageClient,
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
)
from beacons.companies import Company
from beacons.ingest import ingest_alphavantage_fundamentals

IBM = Company(name="IBM", ticker="IBM", alphavantage_symbol="IBM")
BERKSHIRE = Company(name="Berkshire", ticker="BRK.B", alphavantage_symbol="BRK-B")
ALL_FUNCTIONS = tuple(AlphaVantageFunction)


def ignore_delay(_: float) -> None:
    """Replaces the wait between requests."""


class FakeSource:
    def __init__(self, errors: Mapping[str, AlphaVantageError] | None = None) -> None:
        self.calls: list[tuple[AlphaVantageFunction, str]] = []
        self._errors = errors or {}

    def fetch(self, function: AlphaVantageFunction, symbol: str) -> dict[str, Any]:
        self.calls.append((function, symbol))
        if symbol in self._errors:
            raise self._errors[symbol]
        return {"function": function.value, "symbol": symbol}


class FakeReplies:
    def __init__(self) -> None:
        self.stored: dict[tuple[AlphaVantageFunction, str], Any] = {}

    def write(
        self, function: AlphaVantageFunction, ticker: str, payload: Mapping[str, Any]
    ) -> None:
        self.stored[function, ticker] = payload

    def read(self, function: AlphaVantageFunction, ticker: str) -> Any:
        return self.stored[function, ticker]

    def tickers(self, function: AlphaVantageFunction) -> set[str]:
        return {ticker for stored_function, ticker in self.stored if stored_function == function}


def test_ingest_stores_the_reply_of_each_endpoint() -> None:
    source = FakeSource()
    replies = FakeReplies()

    result = ingest_alphavantage_fundamentals(
        [IBM], ALL_FUNCTIONS, source=source, replies=replies, sleep=ignore_delay
    )

    assert source.calls == [(function, "IBM") for function in AlphaVantageFunction]
    assert replies.stored == {
        (function, "IBM"): {"function": function.value, "symbol": "IBM"}
        for function in AlphaVantageFunction
    }
    assert result.is_complete


def test_ingest_waits_between_requests() -> None:
    delays: list[float] = []

    ingest_alphavantage_fundamentals(
        [IBM],
        ALL_FUNCTIONS,
        source=FakeSource(),
        replies=FakeReplies(),
        request_delay_seconds=3,
        sleep=delays.append,
    )

    assert delays == [3, 3, 3]


class EmptyResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return {}


class EmptySession:
    def get(self, url: str, *, params: dict[str, str], timeout: float) -> EmptyResponse:
        return EmptyResponse()


def test_ingest_does_not_write_empty_payload() -> None:
    replies = FakeReplies()

    result = ingest_alphavantage_fundamentals(
        [IBM],
        ALL_FUNCTIONS,
        source=AlphaVantageClient("key", session=EmptySession()),
        replies=replies,
        sleep=ignore_delay,
    )

    assert replies.stored == {}
    assert result.failed_tickers == ("IBM",)


def test_ingest_fetches_by_symbol_and_stores_by_ticker() -> None:
    source = FakeSource()
    replies = FakeReplies()

    ingest_alphavantage_fundamentals(
        [BERKSHIRE], ALL_FUNCTIONS, source=source, replies=replies, sleep=ignore_delay
    )

    assert {symbol for _, symbol in source.calls} == {"BRK-B"}
    assert {ticker for _, ticker in replies.stored} == {"BRK.B"}


def test_ingest_logs_a_bad_ticker_and_continues(caplog: pytest.LogCaptureFixture) -> None:
    source = FakeSource({"BRK-B": AlphaVantageError("no such symbol")})
    replies = FakeReplies()
    delays: list[float] = []

    result = ingest_alphavantage_fundamentals(
        [BERKSHIRE, IBM],
        ALL_FUNCTIONS,
        source=source,
        replies=replies,
        request_delay_seconds=3,
        sleep=delays.append,
    )

    assert set(replies.stored) == {(function, "IBM") for function in AlphaVantageFunction}
    assert result.failed_tickers == ("BRK.B",)
    assert not result.stopped_early
    assert not result.is_complete
    assert len(delays) == len(source.calls) - 1
    errors = [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]
    assert errors == ["BRK.B: no such symbol"] * len(AlphaVantageFunction)


def test_ingest_stops_when_all_calls_are_refused(caplog: pytest.LogCaptureFixture) -> None:
    source = FakeSource({"BRK-B": AlphaVantageRefusedError("limit reached")})
    replies = FakeReplies()

    result = ingest_alphavantage_fundamentals(
        [IBM, BERKSHIRE, IBM], ALL_FUNCTIONS, source=source, replies=replies, sleep=ignore_delay
    )

    assert set(replies.stored) == {(function, "IBM") for function in AlphaVantageFunction}
    assert len(source.calls) == len(AlphaVantageFunction) + 1
    assert result.stopped_early
    assert not result.is_complete
    assert "Stopping at BRK.B: limit reached" in caplog.messages


def test_ingest_fetches_only_the_given_functions() -> None:
    source = FakeSource()

    ingest_alphavantage_fundamentals(
        [IBM, BERKSHIRE],
        [AlphaVantageFunction.INCOME_STATEMENT],
        source=source,
        replies=FakeReplies(),
        sleep=ignore_delay,
    )

    assert source.calls == [
        (AlphaVantageFunction.INCOME_STATEMENT, "IBM"),
        (AlphaVantageFunction.INCOME_STATEMENT, "BRK-B"),
    ]
