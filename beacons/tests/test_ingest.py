from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
from fake_http import FakeHttp

from beacons.alphavantage import (
    AlphaVantageClient,
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
)
from beacons.companies import Company
from beacons.ingest import (
    StatementRequest,
    ingest_alphavantage_fundamentals,
    request_all,
    request_most_needed,
)

IBM = Company(name="IBM", ticker="IBM", alphavantage_symbol="IBM")
BERKSHIRE = Company(name="Berkshire", ticker="BRK.B", alphavantage_symbol="BRK-B")
ALL_FUNCTIONS = tuple(AlphaVantageFunction)


def ignore_delay(_: float) -> None:
    """Replaces the wait between requests."""


class FakeSource(AlphaVantageClient):
    def __init__(self, errors: Mapping[str, AlphaVantageError] | None = None) -> None:
        super().__init__("key")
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
        self.written: dict[tuple[AlphaVantageFunction, str], datetime] = {}

    def write(
        self, function: AlphaVantageFunction, ticker: str, payload: Mapping[str, Any]
    ) -> None:
        self.stored[function, ticker] = payload

    def read(self, function: AlphaVantageFunction, ticker: str) -> Any:
        return self.stored[function, ticker]

    def stored_at(self, function: AlphaVantageFunction) -> dict[str, datetime]:
        return {
            ticker: self.written.get((stored_function, ticker), datetime.now(UTC))
            for stored_function, ticker in self.stored
            if stored_function == function
        }


def test_ingest_stores_the_reply_of_each_endpoint() -> None:
    source = FakeSource()
    replies = FakeReplies()

    result = ingest_alphavantage_fundamentals(
        request_all([IBM], ALL_FUNCTIONS), source=source, replies=replies, sleep=ignore_delay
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
        request_all([IBM], ALL_FUNCTIONS),
        source=FakeSource(),
        replies=FakeReplies(),
        request_delay_seconds=3,
        sleep=delays.append,
    )

    assert delays == [3, 3, 3]


def test_ingest_does_not_write_empty_payload() -> None:
    replies = FakeReplies()

    result = ingest_alphavantage_fundamentals(
        request_all([IBM], ALL_FUNCTIONS),
        source=AlphaVantageClient("key", session=FakeHttp({}).session),
        replies=replies,
        sleep=ignore_delay,
    )

    assert replies.stored == {}
    assert result.failed_tickers == ("IBM",)


def test_ingest_fetches_by_symbol_and_stores_by_ticker() -> None:
    source = FakeSource()
    replies = FakeReplies()

    ingest_alphavantage_fundamentals(
        request_all([BERKSHIRE], ALL_FUNCTIONS), source=source, replies=replies, sleep=ignore_delay
    )

    assert {symbol for _, symbol in source.calls} == {"BRK-B"}
    assert {ticker for _, ticker in replies.stored} == {"BRK.B"}


def test_ingest_logs_each_stored_statement(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    count = len(ALL_FUNCTIONS)

    ingest_alphavantage_fundamentals(
        request_all([IBM], ALL_FUNCTIONS),
        source=FakeSource(),
        replies=FakeReplies(),
        sleep=ignore_delay,
    )

    assert f"Stored IBM {ALL_FUNCTIONS[-1].value}, call {count} of {count}." in caplog.messages


def test_ingest_logs_a_bad_ticker_and_continues(caplog: pytest.LogCaptureFixture) -> None:
    source = FakeSource({"BRK-B": AlphaVantageError("no such symbol")})
    replies = FakeReplies()
    delays: list[float] = []

    result = ingest_alphavantage_fundamentals(
        request_all([BERKSHIRE, IBM], ALL_FUNCTIONS),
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
        request_all([IBM, BERKSHIRE, IBM], ALL_FUNCTIONS),
        source=source,
        replies=replies,
        sleep=ignore_delay,
    )

    assert set(replies.stored) == {(function, "IBM") for function in AlphaVantageFunction}
    assert len(source.calls) == len(AlphaVantageFunction) + 1
    assert result.stopped_early
    assert not result.is_complete
    assert "Stopping at BRK.B: limit reached" in caplog.messages


INCOME_STATEMENT = AlphaVantageFunction.INCOME_STATEMENT
BALANCE_SHEET = AlphaVantageFunction.BALANCE_SHEET
FUNCTIONS = (INCOME_STATEMENT, BALANCE_SHEET)


def replies_from(
    days: Mapping[tuple[AlphaVantageFunction, str], int],
    payloads: Mapping[tuple[AlphaVantageFunction, str], Mapping[str, Any]] | None = None,
) -> FakeReplies:
    """Replies that were stored on the given days of December, empty unless given."""

    replies = FakeReplies()
    for (function, ticker), day in days.items():
        replies.write(function, ticker, (payloads or {}).get((function, ticker), {}))
        replies.written[function, ticker] = datetime(2026, 12, day, tzinfo=UTC)
    return replies


def test_statements_never_fetched_come_first_then_the_oldest(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    replies = replies_from(
        {(INCOME_STATEMENT, "IBM"): 12, (BALANCE_SHEET, "IBM"): 11, (INCOME_STATEMENT, "BRK.B"): 3}
    )

    requests = request_most_needed([IBM, BERKSHIRE], FUNCTIONS, replies, 4)

    assert requests == [
        StatementRequest(BERKSHIRE, BALANCE_SHEET),
        StatementRequest(BERKSHIRE, INCOME_STATEMENT),
        StatementRequest(IBM, BALANCE_SHEET),
        StatementRequest(IBM, INCOME_STATEMENT),
    ]
    assert "1 of 4 statements were never fetched." in caplog.messages


def test_companies_with_missing_statements_come_in_random_order() -> None:
    companies = [Company(name=f"C{n}", ticker=f"C{n}", alphavantage_symbol="C") for n in range(50)]

    runs = [request_most_needed(companies, FUNCTIONS, FakeReplies(), 100) for _ in range(2)]

    for requests in runs:
        order = [request.company for request in requests[::2]]
        assert requests == request_all(order, FUNCTIONS)
        assert order != companies
        assert set(order) == set(companies)
    assert runs[0] != runs[1]


def test_refused_statements_are_still_needed_in_the_next_run() -> None:
    replies = FakeReplies()
    requests = request_all([IBM, BERKSHIRE], FUNCTIONS)

    refusing = FakeSource({"BRK-B": AlphaVantageRefusedError("limit reached")})
    ingest_alphavantage_fundamentals(requests, source=refusing, replies=replies, sleep=ignore_delay)

    assert request_most_needed([IBM, BERKSHIRE], FUNCTIONS, replies, 2) == [
        StatementRequest(BERKSHIRE, INCOME_STATEMENT),
        StatementRequest(BERKSHIRE, BALANCE_SHEET),
    ]


def test_a_newest_report_without_currency_is_fetched_again_after_a_week(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    incomplete = {
        "annualReports": [{"fiscalDateEnding": "2025-12-31", "reportedCurrency": "USD"}],
        "quarterlyReports": [
            {"fiscalDateEnding": "2026-09-30", "reportedCurrency": "None"},
            {"fiscalDateEnding": "2026-06-30", "reportedCurrency": "USD"},
        ],
    }
    replies = replies_from(
        {(INCOME_STATEMENT, "IBM"): 3, (BALANCE_SHEET, "IBM"): 17, (INCOME_STATEMENT, "BRK.B"): 18},
        {(BALANCE_SHEET, "IBM"): incomplete, (INCOME_STATEMENT, "BRK.B"): incomplete},
    )

    requests = request_most_needed(
        [IBM, BERKSHIRE], FUNCTIONS, replies, 4, now=datetime(2026, 12, 24, tzinfo=UTC)
    )

    assert requests == [
        StatementRequest(BERKSHIRE, BALANCE_SHEET),
        StatementRequest(IBM, BALANCE_SHEET),
        StatementRequest(IBM, INCOME_STATEMENT),
        StatementRequest(BERKSHIRE, INCOME_STATEMENT),
    ]
    assert "1 statements had a newest report without currency 7 days ago or longer." in (
        caplog.messages
    )
