import traceback
from typing import Any

import pytest
import requests

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction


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
    session = FakeSession({"symbol": "IBM", "annualReports": []})
    client = AlphaVantageClient("key", session=session)

    payload = client.fetch(AlphaVantageFunction.INCOME_STATEMENT, "ibm")

    assert payload == {"symbol": "IBM", "annualReports": []}
    assert session.params == {
        "function": "INCOME_STATEMENT",
        "symbol": "IBM",
        "apikey": "key",
    }


def test_client_raises_for_api_note() -> None:
    session = FakeSession({"Note": "rate limited"})
    client = AlphaVantageClient("key", session=session)

    with pytest.raises(AlphaVantageError, match="rate limited"):
        client.fetch_income_statement("IBM")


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
        client.fetch_income_statement("IBM")

    assert str(caught.value) == f"INCOME_STATEMENT request for IBM failed: {reason}"
    assert "SECRETKEY" not in "".join(traceback.format_exception(caught.value))


def test_api_message_does_not_expose_api_key() -> None:
    session = FakeSession({"Information": "We have detected your API key as SECRETKEY."})
    client = AlphaVantageClient("SECRETKEY", session=session)

    with pytest.raises(AlphaVantageError, match="API key as <redacted>"):
        client.fetch_income_statement("IBM")


def test_client_rejects_empty_payload() -> None:
    client = AlphaVantageClient("key", session=FakeSession({}))

    with pytest.raises(AlphaVantageError, match="CASH_FLOW returned no data for IBM"):
        client.fetch_cash_flow("IBM")
