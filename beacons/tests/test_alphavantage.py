import traceback
from typing import Any

import pytest
import requests

from beacons.alphavantage import (
    AlphaVantageClient,
    AlphaVantageError,
    AlphaVantageFunction,
    AlphaVantageRefusedError,
)


class FakeResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self._payload


class FakeSession:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.params: dict[str, str] | None = None

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
    ) -> FakeResponse:
        self.params = params
        return FakeResponse(self.payload)


def test_client_fetches_supported_endpoint() -> None:
    reply = {"symbol": "IBM", "annualReports": [{"fiscalDateEnding": "2025-12-31"}]}
    session = FakeSession(reply)
    client = AlphaVantageClient("key", session=session)

    payload = client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "ibm")

    assert payload == reply
    assert session.params == {
        "function": "INCOME_STATEMENT",
        "symbol": "IBM",
        "apikey": "key",
    }


def test_client_raises_for_api_note() -> None:
    session = FakeSession({"Note": "rate limited"})
    client = AlphaVantageClient("key", session=session)

    with pytest.raises(AlphaVantageError, match="rate limited"):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


class FailingSession:
    def __init__(self, error: requests.RequestException) -> None:
        self._error = error

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
    ) -> FakeResponse:
        raise self._error


def http_error_with_key_in_url() -> requests.HTTPError:
    response = requests.Response()
    response.status_code = 500
    return requests.HTTPError("500 for url: /query?apikey=SECRETKEY", response=response)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (http_error_with_key_in_url(), "HTTPError (HTTP 500)"),
        (requests.ConnectionError("url: /query?apikey=SECRETKEY"), "ConnectionError"),
    ],
)
def test_request_failure_does_not_expose_api_key(
    error: requests.RequestException, reason: str
) -> None:
    client = AlphaVantageClient("SECRETKEY", session=FailingSession(error))

    with pytest.raises(AlphaVantageError) as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")

    assert str(caught.value) == f"INCOME_STATEMENT request for IBM failed: {reason}"
    assert "SECRETKEY" not in "".join(traceback.format_exception(caught.value))


def test_api_message_does_not_expose_api_key() -> None:
    session = FakeSession({"Information": "We have detected your API key as SECRETKEY."})
    client = AlphaVantageClient("SECRETKEY", session=session)

    with pytest.raises(AlphaVantageError, match="API key as <redacted>"):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


def test_client_rejects_empty_payload() -> None:
    client = AlphaVantageClient("key", session=FakeSession({}))

    with pytest.raises(AlphaVantageError, match="CASH_FLOW returned no data for IBM"):
        client.fetch(AlphaVantageFunction.CASH_FLOW, "IBM")


def test_client_rejects_statements_without_reports() -> None:
    reply = {"symbol": "IBM", "annualReports": [], "quarterlyReports": []}
    client = AlphaVantageClient("key", session=FakeSession(reply))

    with pytest.raises(AlphaVantageError, match="INCOME_STATEMENT returned no data for IBM") as (
        caught
    ):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")
    assert not isinstance(caught.value, AlphaVantageRefusedError)


def test_client_accepts_statements_with_only_quarterly_reports() -> None:
    reply = {"symbol": "NEW", "annualReports": [], "quarterlyReports": [{}]}
    client = AlphaVantageClient("key", session=FakeSession(reply))

    assert client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "NEW") == reply


def test_client_accepts_shares_outstanding_without_report_lists() -> None:
    reply = {"symbol": "IBM", "data": [{"date": "2025-12-31"}]}
    client = AlphaVantageClient("key", session=FakeSession(reply))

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
    client = AlphaVantageClient("key", session=FakeSession(payload))

    with pytest.raises(AlphaVantageRefusedError):
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")


@pytest.mark.parametrize(("status_code", "refused"), [(429, True), (403, True), (500, False)])
def test_http_status_decides_if_all_calls_are_refused(status_code: int, refused: bool) -> None:
    response = requests.Response()
    response.status_code = status_code
    client = AlphaVantageClient(
        "key", session=FailingSession(requests.HTTPError("failed", response=response))
    )

    with pytest.raises(AlphaVantageError) as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "IBM")

    assert isinstance(caught.value, AlphaVantageRefusedError) == refused


def test_bad_symbol_fails_only_its_own_request() -> None:
    session = FakeSession({"Error Message": "Invalid API call."})
    client = AlphaVantageClient("key", session=session)

    with pytest.raises(AlphaVantageError, match="for NOPE failed: Invalid API call") as caught:
        client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "NOPE")

    assert not isinstance(caught.value, AlphaVantageRefusedError)
