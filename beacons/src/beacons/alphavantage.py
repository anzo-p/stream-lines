"""Alpha Vantage API client."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Protocol

import requests


class AlphaVantageFunction(StrEnum):
    """Supported Alpha Vantage company fundamentals endpoints."""

    INCOME_STATEMENT = "INCOME_STATEMENT"
    BALANCE_SHEET = "BALANCE_SHEET"
    CASH_FLOW = "CASH_FLOW"
    SHARES_OUTSTANDING = "SHARES_OUTSTANDING"


class AlphaVantageError(RuntimeError):
    """Raised when Alpha Vantage returns an error or unusable response."""


class AlphaVantageRefusedError(AlphaVantageError):
    """Raised when the call limit is reached or the key is rejected, so every call would fail."""


HTTP_STATUSES_REFUSING_ALL_CALLS = (401, 403, 429)

# The lists of reports in an income statement, balance sheet or cash flow reply.
REPORTS_BY_PERIOD_TYPE = {"annual": "annualReports", "quarterly": "quarterlyReports"}


class JsonResponse(Protocol):
    """HTTP response surface needed by the client."""

    def raise_for_status(self) -> None: ...

    def json(self) -> Any: ...


class HttpSession(Protocol):
    """HTTP session surface needed by the client."""

    def get(
        self,
        url: str,
        *,
        params: dict[str, str],
        timeout: float,
    ) -> JsonResponse: ...


class AlphaVantageClient:
    """Small client for Alpha Vantage company fundamentals endpoints."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://www.alphavantage.co/query",
        timeout_seconds: float = 30.0,
        session: HttpSession | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key must be non-empty.")

        self._api_key = api_key
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._session: HttpSession = session or requests.Session()

    def fetch(self, function: AlphaVantageFunction, symbol: str) -> dict[str, Any]:
        """Fetch one Alpha Vantage endpoint for one symbol."""

        normalized_symbol = symbol.strip().upper()
        if not normalized_symbol:
            raise ValueError("symbol must be non-empty.")
        request = f"{function.value} request for {normalized_symbol}"

        try:
            response = self._session.get(
                self._base_url,
                params={
                    "function": function.value,
                    "symbol": normalized_symbol,
                    "apikey": self._api_key,
                },
                timeout=self._timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as error:
            error_type = (
                AlphaVantageRefusedError if _refuses_all_calls(error) else AlphaVantageError
            )
            raise error_type(f"{request} failed: {_describe_without_url(error)}") from None

        if not isinstance(payload, dict):
            raise AlphaVantageError(f"{request} failed: response is not a JSON object.")

        self._raise_for_api_error(request, payload)
        if not _has_data(function, payload):
            raise AlphaVantageError(f"{function.value} returned no data for {normalized_symbol}.")
        return payload

    def fetch_income_statement(self, symbol: str) -> dict[str, Any]:
        """Fetch the income statement endpoint for a symbol."""

        return self.fetch(AlphaVantageFunction.INCOME_STATEMENT, symbol)

    def fetch_balance_sheet(self, symbol: str) -> dict[str, Any]:
        """Fetch the balance sheet endpoint for a symbol."""

        return self.fetch(AlphaVantageFunction.BALANCE_SHEET, symbol)

    def fetch_cash_flow(self, symbol: str) -> dict[str, Any]:
        """Fetch the cash flow endpoint for a symbol."""

        return self.fetch(AlphaVantageFunction.CASH_FLOW, symbol)

    def fetch_shares_outstanding(self, symbol: str) -> dict[str, Any]:
        """Fetch the shares outstanding endpoint for a symbol."""

        return self.fetch(AlphaVantageFunction.SHARES_OUTSTANDING, symbol)

    def _raise_for_api_error(self, request: str, payload: Mapping[str, Any]) -> None:
        for error_key in ("Error Message", "Note", "Information"):
            value = payload.get(error_key)
            if isinstance(value, str) and value.strip():
                # "Error Message" is about the one request, unless it rejects the key itself.
                concerns_one_request = error_key == "Error Message" and "apikey" not in value
                error_type = AlphaVantageError if concerns_one_request else AlphaVantageRefusedError
                message = value.strip().replace(self._api_key, "<redacted>")
                raise error_type(f"{request} failed: {message}")


def _has_data(function: AlphaVantageFunction, payload: Mapping[str, Any]) -> bool:
    if function is AlphaVantageFunction.SHARES_OUTSTANDING:
        return bool(payload)
    return any(payload.get(reports_field) for reports_field in REPORTS_BY_PERIOD_TYPE.values())


def _refuses_all_calls(error: requests.RequestException) -> bool:
    return (
        error.response is not None
        and error.response.status_code in HTTP_STATUSES_REFUSING_ALL_CALLS
    )


def _describe_without_url(error: requests.RequestException) -> str:
    error_name = type(error).__name__
    if error.response is None:
        return error_name
    return f"{error_name} (HTTP {error.response.status_code})"
