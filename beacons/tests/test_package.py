from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
from boto3.session import Session

from beacons import __version__
from beacons.__main__ import main
from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import Company, load_companies
from beacons.config import Config
from beacons.datasets import Dataset, DatasetError


def test_version_is_defined() -> None:
    assert __version__


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setenv("S3_DATA_BUCKET", "test-bucket")


@pytest.mark.parametrize(
    ("is_downloaded", "is_published", "exit_code"),
    [(True, True, 0), (False, True, 1), (True, False, 1)],
)
def test_main_publishes_after_downloading(
    monkeypatch: pytest.MonkeyPatch, is_downloaded: bool, is_published: bool, exit_code: int
) -> None:
    steps: list[tuple[str, int]] = []

    def download(
        config: Config,
        session: Session,
        functions: Sequence[AlphaVantageFunction],
        companies: Sequence[Company],
    ) -> bool:
        assert functions == (AlphaVantageFunction.INCOME_STATEMENT,)
        steps.append(("download", len(companies)))
        return is_downloaded

    def publish(
        config: Config,
        session: Session,
        datasets: Mapping[AlphaVantageFunction, Dataset],
        companies: Sequence[Company],
    ) -> bool:
        steps.append(("publish", len(companies)))
        return is_published

    monkeypatch.setattr("beacons.__main__._download", download)
    monkeypatch.setattr("beacons.__main__._publish", publish)
    all_companies = len(load_companies())

    assert main([]) == exit_code
    assert steps == [("download", 25), ("publish", all_companies)]

    steps.clear()
    assert main(["--random", "1"]) == exit_code
    assert steps == [("download", 1), ("publish", all_companies)]

    steps.clear()
    assert main(["--publish-only"]) == (0 if is_published else 1)
    assert steps == [("publish", all_companies)]


@pytest.mark.parametrize(
    "options",
    [
        ["--publish-only", "--ticker", "IBM"],
        ["--publish-only", "--random", "1"],
        ["--publish-only", "--output", "new-folder"],
        ["--random", "1", "--ticker", "IBM"],
        ["--random", "25", "--ticker", "IBM"],
        ["--random", "0"],
        ["--random", "many"],
        ["--config", "config.yaml"],
    ],
)
def test_wrong_options_are_rejected(options: list[str]) -> None:
    with pytest.raises(SystemExit):
        main(options)


def test_nothing_is_fetched_if_the_schema_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse() -> None:
        raise DatasetError("The schema changed.")

    monkeypatch.setattr("beacons.__main__.load_statement_datasets", refuse)
    monkeypatch.setattr("beacons.__main__.Session", None)

    with pytest.raises(SystemExit) as stopped:
        main([])
    assert stopped.value.code == 2
    assert "The schema changed." in capsys.readouterr().err


def test_missing_setting_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("S3_DATA_BUCKET")

    with pytest.raises(SystemExit):
        main([])
    assert "Set S3_DATA_BUCKET in the environment." in capsys.readouterr().err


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
    monkeypatch.setattr("beacons.__main__.Session", lambda **_: None)
    monkeypatch.setattr(AlphaVantageClient, "fetch", fetch)
    return requests


def test_output_writes_income_statements_to_a_local_folder(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]]
) -> None:
    output = tmp_path / "berkshire"

    args = ["--ticker", "BRK.B", "--output", str(output)]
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
        main([*tickers, "--output", str(output)])
    assert fetched == []


def test_output_is_checked_before_fetching(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]]
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()

    for output in (existing, tmp_path / "no-such-folder" / "new"):
        with pytest.raises(SystemExit):
            main(["--ticker", "IBM", "--output", str(output)])
    assert fetched == []
    assert list(existing.iterdir()) == []


def test_output_is_not_written_when_the_request_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fetched: list[Any]
) -> None:
    def fail(*_: Any) -> Any:
        raise AlphaVantageError("limit reached")

    monkeypatch.setattr(AlphaVantageClient, "fetch", fail)
    output = tmp_path / "new"

    args = ["--ticker", "IBM", "--output", str(output)]
    assert main(args) == 1
    assert not output.exists()
