from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from beacons import __version__
from beacons.__main__ import main
from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import Company, load_companies
from beacons.config import AppConfig
from beacons.datasets import Dataset

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "config.example.yaml"


def test_version_is_defined() -> None:
    assert __version__


def test_main_exits_successfully() -> None:
    assert main() == 0


def test_main_accepts_argv() -> None:
    assert main([]) == 0


@pytest.mark.parametrize(
    ("is_downloaded", "is_published", "exit_code"),
    [(True, True, 0), (False, True, 1), (True, False, 1)],
)
def test_main_publishes_after_downloading(
    monkeypatch: pytest.MonkeyPatch, is_downloaded: bool, is_published: bool, exit_code: int
) -> None:
    steps: list[tuple[str, int]] = []

    def download(config: AppConfig, companies: Sequence[Company]) -> bool:
        steps.append(("download", len(companies)))
        return is_downloaded

    def publish(config: AppConfig, dataset: Dataset, companies: Sequence[Company]) -> bool:
        steps.append(("publish", len(companies)))
        return is_published

    monkeypatch.setattr("beacons.__main__._download", download)
    monkeypatch.setattr("beacons.__main__._publish", publish)
    all_companies = len(load_companies())

    assert main(["--config", str(EXAMPLE_CONFIG)]) == exit_code
    assert steps == [("download", 6), ("publish", all_companies)]

    steps.clear()
    assert main(["--config", str(EXAMPLE_CONFIG), "--publish-only"]) == (0 if is_published else 1)
    assert steps == [("publish", all_companies)]


@pytest.mark.parametrize("option", [["--ticker", "IBM"], ["--output", "new-folder"]])
def test_publish_only_takes_no_other_option(option: list[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--config", str(EXAMPLE_CONFIG), "--publish-only", *option])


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
    monkeypatch.setattr("beacons.__main__.boto3", None)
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
