from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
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
from beacons.ingest import StatementRequest


def test_version_is_defined() -> None:
    assert __version__


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setenv("S3_DATA_BUCKET", "test-bucket")


class FakeStoredReplies:
    """Only Verizon is stored, and only its income statement."""

    def stored_at(self, function: AlphaVantageFunction) -> dict[str, datetime]:
        is_stored = function is AlphaVantageFunction.INCOME_STATEMENT
        return {"VZ": datetime(2026, 12, 13, tzinfo=UTC)} if is_stored else {}

    def read(self, function: AlphaVantageFunction, ticker: str) -> dict[str, Any]:
        return {}


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Records each download with its number of calls, and each publication with its companies."""

    steps: list[tuple[str, int]] = []

    def download(_: Session, requests: Sequence[StatementRequest], replies: Any) -> bool:
        steps.append(("download", len(requests)))
        return True

    def publish(
        config: Config,
        session: Session,
        datasets: Mapping[AlphaVantageFunction, Dataset],
        companies: Sequence[Company],
    ) -> bool:
        assert tuple(datasets) == (
            AlphaVantageFunction.INCOME_STATEMENT,
            AlphaVantageFunction.BALANCE_SHEET,
            AlphaVantageFunction.CASH_FLOW,
        )
        steps.append(("publish", len(companies)))
        return True

    monkeypatch.setattr("beacons.__main__._raw_replies", lambda *_: FakeStoredReplies())
    monkeypatch.setattr("beacons.__main__._download", download)
    monkeypatch.setattr("beacons.__main__._publish", publish)
    return steps


@pytest.mark.parametrize(
    ("options", "calls"),
    [
        ([], 25),
        (["--calls", "7"], 7),
        (["--calls", "1000"], 3 * len(load_companies())),
        (["--ticker", "IBM"], 3),
        (["--ticker", "IBM", "--ticker", "VZ"], 6),
    ],
)
def test_main_publishes_after_downloading(
    runs: list[tuple[str, int]], options: list[str], calls: int
) -> None:
    assert main(options) == 0
    assert runs == [("download", calls), ("publish", len(load_companies()))]


def test_publish_only_downloads_nothing(runs: list[tuple[str, int]]) -> None:
    assert main(["--publish-only"]) == 0
    assert runs == [("publish", len(load_companies()))]


@pytest.mark.parametrize("failing", ["_download", "_publish"])
def test_exit_code_is_1_if_a_step_is_incomplete(
    runs: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    monkeypatch.setattr(f"beacons.__main__.{failing}", lambda *_: False)

    assert main([]) == 1
    assert len(runs) == 1


@pytest.mark.parametrize(
    "options",
    [
        ["--publish-only", "--ticker", "IBM"],
        ["--publish-only", "--calls", "1"],
        ["--publish-only", "--output", "new-folder"],
        ["--calls", "1", "--ticker", "IBM"],
        ["--calls", "25", "--ticker", "IBM"],
        ["--calls", "0"],
        ["--calls", "many"],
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


AMOUNTS = {
    AlphaVantageFunction.INCOME_STATEMENT: {"totalRevenue": "371000000000", "netIncome": "89"},
    AlphaVantageFunction.BALANCE_SHEET: {"totalAssets": "1200", "totalShareholderEquity": "700"},
    AlphaVantageFunction.CASH_FLOW: {"operatingCashflow": "-30"},
}


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[AlphaVantageFunction, str]]:
    """Answers each request with one annual report and records it. S3 is out of reach."""

    requests: list[tuple[AlphaVantageFunction, str]] = []

    def fetch(_: AlphaVantageClient, function: AlphaVantageFunction, symbol: str) -> Any:
        requests.append((function, symbol))
        report = {"fiscalDateEnding": "2025-12-31", **AMOUNTS[function]}
        return {"symbol": symbol, "annualReports": [report], "quarterlyReports": []}

    monkeypatch.setattr("beacons.__main__.get_alphavantage_api_key", lambda *_: "key")
    monkeypatch.setattr("beacons.__main__.Session", lambda **_: None)
    monkeypatch.setattr(AlphaVantageClient, "fetch", fetch)
    return requests


def test_output_writes_each_table_to_a_local_folder(
    tmp_path: Path, fetched: list[tuple[AlphaVantageFunction, str]]
) -> None:
    output = tmp_path / "berkshire"

    args = ["--ticker", "BRK.B", "--output", str(output)]
    assert main(args) == 0

    assert fetched == [(function, "BRK-B") for function in AMOUNTS]
    for table, column, amount in (
        ("company_income_statements", "total_revenue", 371000000000.0),
        ("company_balance_sheets", "total_assets", 1200.0),
        ("company_cash_flows", "operating_cashflow", -30.0),
    ):
        (parquet,) = output.glob(f"{table}/releases/*/partition_start=2025-01-01/*.parquet")
        (row,) = pq.ParquetFile(parquet).read().to_pylist()
        assert (row["ticker"], row[column]) == ("BRK.B", amount)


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
