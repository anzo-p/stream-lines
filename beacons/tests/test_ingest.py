from collections.abc import Mapping
from typing import Any

import pytest

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.config import AlphaVantageConfig, AppConfig, AwsConfig
from beacons.ingest import ingest_alphavantage_fundamentals


class FakeSource:
    def __init__(self) -> None:
        self.calls: list[tuple[AlphaVantageFunction, str]] = []

    def fetch(self, function: AlphaVantageFunction, ticker: str) -> dict[str, Any]:
        self.calls.append((function, ticker))
        return {"function": function.value, "symbol": ticker}


class FakeWriter:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def write_json(self, key_parts: tuple[str, ...], payload: Mapping[str, Any]) -> str:
        self.calls.append((key_parts, dict(payload)))
        return "/".join(key_parts)


def test_ingest_fetches_and_writes_each_configured_payload() -> None:
    config = AppConfig(
        aws=AwsConfig(
            region="eu-north-1",
            secret_id="secret",
            s3_bucket="bucket",
            s3_prefix="alphavantage",
            glue_database="market_data",
        ),
        alphavantage=AlphaVantageConfig(request_delay_seconds=0),
        tickers=("IBM",),
    )
    source = FakeSource()
    writer = FakeWriter()

    stored_objects = ingest_alphavantage_fundamentals(config, source=source, writer=writer)

    assert source.calls == [(function, "IBM") for function in AlphaVantageFunction]
    assert writer.calls == [
        ((function.value, "IBM.json"), {"function": function.value, "symbol": "IBM"})
        for function in AlphaVantageFunction
    ]
    assert tuple(stored_object.key for stored_object in stored_objects) == tuple(
        f"{function.value}/IBM.json" for function in AlphaVantageFunction
    )


def test_ingest_waits_between_requests() -> None:
    config = AppConfig(
        aws=AwsConfig(
            region="eu-north-1",
            secret_id="secret",
            s3_bucket="bucket",
            s3_prefix="alphavantage",
            glue_database="market_data",
        ),
        alphavantage=AlphaVantageConfig(request_delay_seconds=3),
        tickers=("IBM",),
    )
    delays: list[float] = []

    ingest_alphavantage_fundamentals(
        config,
        source=FakeSource(),
        writer=FakeWriter(),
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
    config = AppConfig(
        aws=AwsConfig(
            region="eu-north-1",
            secret_id="secret",
            s3_bucket="bucket",
            s3_prefix="alphavantage",
            glue_database="market_data",
        ),
        alphavantage=AlphaVantageConfig(request_delay_seconds=0),
        tickers=("IBM",),
    )
    writer = FakeWriter()

    with pytest.raises(AlphaVantageError):
        ingest_alphavantage_fundamentals(
            config,
            source=AlphaVantageClient("key", session=EmptySession()),
            writer=writer,
        )

    assert writer.calls == []
