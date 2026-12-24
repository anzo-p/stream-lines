import traceback

import pytest
import requests
from fake_http import FakeHttp

from beacons.alphavantage import (
    AlphaVantageClient,
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
    newest_report_lacks_currency,
)


def test_client_fetches_supported_endpoint() -> None:
    reply = {"symbol": "IBM", "annualReports": [{"fiscalDateEnding": "2025-12-31"}]}
    http = FakeHttp(reply)
    client = AlphaVantageClient("key", session=http.session)

    payload = client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "ibm")

    assert payload == reply
    assert http.params == {
        "function": "INCOME_STATEMENT",
        "symbol": "IBM",
        "apikey": "key",
    }


def test_client_raises_for_api_note() -> None:
    http = FakeHttp({"Note": "rate limited"})
    client = AlphaVantageClient("key", session=http.session)

    with pytest.raises(AlphaVantageError, match="rate limited"):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


@pytest.mark.parametrize(
    ("http", "reason"),
    [
        (FakeHttp(status_code=500), "HTTPError (HTTP 500)"),
        (FakeHttp(error=requests.ConnectionError("/query?apikey=SECRETKEY")), "ConnectionError"),
        (FakeHttp(b"<html>SECRETKEY</html>"), "JSONDecodeError"),
    ],
)
def test_request_failure_does_not_expose_api_key(http: FakeHttp, reason: str) -> None:
    client = AlphaVantageClient("SECRETKEY", session=http.session)

    with pytest.raises(AlphaVantageError) as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")

    assert http.params["apikey"] == "SECRETKEY"
    assert str(caught.value) == f"INCOME_STATEMENT request for IBM failed: {reason}"
    assert "SECRETKEY" not in "".join(traceback.format_exception(caught.value))


def test_api_message_does_not_expose_api_key() -> None:
    http = FakeHttp({"Information": "We have detected your API key as SECRETKEY."})
    client = AlphaVantageClient("SECRETKEY", session=http.session)

    with pytest.raises(AlphaVantageError, match="API key as <redacted>"):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


def test_client_rejects_empty_payload() -> None:
    client = AlphaVantageClient("key", session=FakeHttp({}).session)

    with pytest.raises(AlphaVantageError, match="CASH_FLOW returned no data for IBM"):
        client.fetch(AlphaVantageFunction.CASH_FLOW, "IBM")


def test_client_rejects_statements_without_reports() -> None:
    reply = {"symbol": "IBM", "annualReports": [], "quarterlyReports": []}
    client = AlphaVantageClient("key", session=FakeHttp(reply).session)

    with pytest.raises(AlphaVantageError, match="INCOME_STATEMENT returned no data for IBM") as (
        caught
    ):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")
    assert not isinstance(caught.value, AlphaVantageRefusedError)


def test_client_accepts_statements_with_only_quarterly_reports() -> None:
    reply = {"symbol": "NEW", "annualReports": [], "quarterlyReports": [{}]}
    client = AlphaVantageClient("key", session=FakeHttp(reply).session)

    assert client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "NEW") == reply


def test_client_accepts_shares_outstanding_without_report_lists() -> None:
    reply = {"symbol": "IBM", "data": [{"date": "2025-12-31"}]}
    client = AlphaVantageClient("key", session=FakeHttp(reply).session)

    assert client.fetch(AlphaVantageFunction.SHARES_OUTSTANDING, "IBM") == reply


@pytest.mark.parametrize(
    "payload",
    [
        {"Note": "Our standard API call frequency is 5 calls per minute."},
        {"Information": "Our standard API rate limit is 25 requests per day."},
        {"Error Message": "the parameter apikey is invalid or missing."},
    ],
)
def test_limit_or_rejected_key_refuses_all_calls(payload: dict[str, str]) -> None:
    client = AlphaVantageClient("key", session=FakeHttp(payload).session)

    with pytest.raises(AlphaVantageRefusedError):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


@pytest.mark.parametrize(("status_code", "refused"), [(429, True), (403, True), (500, False)])
def test_http_status_decides_if_all_calls_are_refused(status_code: int, refused: bool) -> None:
    client = AlphaVantageClient("key", session=FakeHttp(status_code=status_code).session)

    with pytest.raises(AlphaVantageError) as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")

    assert isinstance(caught.value, AlphaVantageRefusedError) == refused


def test_bad_symbol_fails_only_its_own_request() -> None:
    http = FakeHttp({"Error Message": "Invalid API call."})
    client = AlphaVantageClient("key", session=http.session)

    with pytest.raises(AlphaVantageError, match="for NOPE failed: Invalid API call") as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "NOPE")

    assert not isinstance(caught.value, AlphaVantageRefusedError)


def report(fiscal_date_ending: str, currency: str) -> dict[str, str]:
    return {"fiscalDateEnding": fiscal_date_ending, "reportedCurrency": currency}


def test_tells_when_the_newest_report_lacks_its_currency() -> None:
    complete = report("2026-09-30", "USD")
    older = report("2026-06-30", "None")
    newest_without = report("2026-12-31", "None")

    assert not newest_report_lacks_currency({"quarterlyReports": [older, complete]})
    assert newest_report_lacks_currency({"quarterlyReports": [complete, newest_without]})
    assert newest_report_lacks_currency(
        {"annualReports": [{"fiscalDateEnding": "2026-12-31"}], "quarterlyReports": [complete]}
    )
    assert not newest_report_lacks_currency({"annualReports": [], "quarterlyReports": "None"})
    assert not newest_report_lacks_currency(None)
