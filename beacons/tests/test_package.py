from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from beacons import __version__
from beacons.__main__ import main
from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.ingest import IngestResult

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "config.example.yaml"


def test_version_is_defined() -> None:
    assert __version__


def test_main_exits_successfully() -> None:
    assert main() == 0


def test_main_accepts_argv() -> None:
    assert main([]) == 0


@pytest.mark.parametrize(
    ("failed_tickers", "stopped_early", "exit_code"),
    [((), False, 0), (("IBM",), False, 1), ((), True, 1)],
)
def test_main_fails_when_data_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    failed_tickers: tuple[str, ...],
    stopped_early: bool,
    exit_code: int,
) -> None:
    result = IngestResult((), failed_tickers, stopped_early)
    monkeypatch.setattr("beacons.__main__.get_alphavantage_api_key", lambda *_: "key")
    monkeypatch.setattr("beacons.__main__.S3JsonWriter", lambda *_, **__: None)
    monkeypatch.setattr(
        "beacons.__main__.ingest_alphavantage_fundamentals", lambda *_, **__: result
    )

    assert main(["--config", str(EXAMPLE_CONFIG)]) == exit_code


INCOME_STATEMENTS = {
    "symbol": "BRK-B",
    "annualReports": [
        {"fiscalDateEnding": "2025-12-31", "totalRevenue": "371000000000", "netIncome": "89000000"}
    ],
    "quarterlyReports": [],
}


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[AlphaVantageFunction, str]]:
    """Answers each request with INCOME_STATEMENTS and records it. S3 is out of reach."""

    requests: list[tuple[AlphaVantageFunction, str]] = []

    def fetch(_: AlphaVantageClient, function: AlphaVantageFunction, symbol: str) -> Any:
        requests.append((function, symbol))
        return INCOME_STATEMENTS

    monkeypatch.setattr("beacons.__main__.get_alphavantage_api_key", lambda *_: "key")
    monkeypatch.setattr("beacons.__main__.S3JsonWriter", None)
    monkeypatch.setattr(AlphaVantageClient, "fetch", fetch)
    return requests


def test_output_writes_income_statements_to_a_local_folder(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]]
) -> None:
    output = tmp_path / "berkshire"

    args = ["--config", str(EXAMPLE_CONFIG), "--ticker", "BRK.B", "--output", str(output)]
    assert main(args) == 0

    assert fetched == [(AlphaVantageFunction.INCOME_STATEMENT, "BRK-B")]
    (parquet,) = output.glob(
        "company_income_statements/releases/*/partition_start=2025-01-01/*.parquet"
    )
    (row,) = pq.ParquetFile(parquet).read().to_pylist()
    assert (row["ticker"], row["total_revenue"]) == ("BRK.B", 371000000000.0)


@pytest.mark.parametrize("tickers", [[], ["--ticker", "IBM", "--ticker", "MSFT"]])
def test_output_needs_one_ticker(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]], tickers: list[str]
) -> None:
    output = tmp_path / "new"

    with pytest.raises(SystemExit):
        main(["--config", str(EXAMPLE_CONFIG), *tickers, "--output", str(output)])
    assert fetched == []


def test_output_is_checked_before_fetching(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]]
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()

    for output in (existing, tmp_path / "no-such-folder" / "new"):
        with pytest.raises(SystemExit):
            main(["--config", str(EXAMPLE_CONFIG), "--ticker", "IBM", "--output", str(output)])
    assert fetched == []
    assert list(existing.iterdir()) == []


def test_output_is_not_written_when_the_request_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fetched: list[Any]
) -> None:
    def fail(*_: Any) -> Any:
        raise AlphaVantageError("limit reached")

    monkeypatch.setattr(AlphaVantageClient, "fetch", fail)
    output = tmp_path / "new"

    args = ["--config", str(EXAMPLE_CONFIG), "--ticker", "IBM", "--output", str(output)]
    assert main(args) == 1
    assert not output.exists()
