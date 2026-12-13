from collections.abc import Mapping
from typing import Any

import pytest

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import Company
from beacons.config import AlphaVantageConfig, AppConfig, AwsConfig
from beacons.ingest import ingest_alphavantage_fundamentals

IBM = Company(name="IBM", ticker="IBM", alphavantage_symbol="IBM")
BERKSHIRE = Company(name="Berkshire", ticker="BRK.B", alphavantage_symbol="BRK-B")


class FakeSource:
    def __init__(self) -> None:
        self.calls: list[tuple[AlphaVantageFunction, str]] = []

    def fetch(self, function: AlphaVantageFunction, symbol: str) -> dict[str, Any]:
        self.calls.append((function, symbol))
        return {"function": function.value, "symbol": symbol}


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
    )
    source = FakeSource()
    writer = FakeWriter()

    stored_objects = ingest_alphavantage_fundamentals(config, [IBM], source=source, writer=writer)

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
    )
    delays: list[float] = []

    ingest_alphavantage_fundamentals(
        config,
        [IBM],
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
    )
    writer = FakeWriter()

    with pytest.raises(AlphaVantageError):
        ingest_alphavantage_fundamentals(
            config,
            [IBM],
            source=AlphaVantageClient("key", session=EmptySession()),
            writer=writer,
        )

    assert writer.calls == []


def test_ingest_fetches_by_symbol_and_stores_by_ticker() -> None:
    config = AppConfig(
        aws=AwsConfig(
            region="eu-north-1",
            secret_id="secret",
            s3_bucket="bucket",
            s3_prefix="alphavantage",
            glue_database="market_data",
        ),
        alphavantage=AlphaVantageConfig(request_delay_seconds=0),
    )
    source = FakeSource()

    stored_objects = ingest_alphavantage_fundamentals(
        config, [BERKSHIRE], source=source, writer=FakeWriter()
    )

    assert {symbol for _, symbol in source.calls} == {"BRK-B"}
    assert {stored_object.ticker for stored_object in stored_objects} == {"BRK.B"}
    assert all(stored_object.key.endswith("/BRK.B.json") for stored_object in stored_objects)
