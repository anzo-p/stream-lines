import io
import re
from datetime import date
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from beacons.datasets import load_dataset
from beacons.release import write_release
from beacons.statements import Row
from beacons.storage import LocalArchive

DATASET = load_dataset("company-income-statements")


class FakeArchive:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def url(self, key: str) -> str:
        return f"s3://bucket/table/{key}"

    def write_new(self, key: str, content: bytes) -> None:
        assert key not in self.files
        self.files[key] = content


def row(ticker: str, fiscal_date_ending: date) -> Row:
    values: Row = {column.property: None for column in DATASET.columns}
    return {
        **values,
        "ticker": ticker,
        "company": ticker,
        "fiscalPeriodType": "annual",
        "fiscalDateEnding": fiscal_date_ending,
        "totalRevenue": 2.0,
        "netIncome": 1.0,
    }


ROWS = [
    row("MSFT", date(2025, 6, 30)),
    row("IBM", date(2025, 12, 31)),
    row("IBM", date(2023, 1, 1)),
]


def test_release_has_one_manifest_and_one_parquet_file_per_year() -> None:
    archive = FakeArchive()

    snapshot = write_release(DATASET, ROWS, archive)

    assert re.fullmatch(r"snapshots/[0-9a-f-]{36}/", snapshot.folder)
    assert snapshot.first_partition == date(2023, 1, 1)
    assert snapshot.last_partition == date(2025, 1, 1)

    tickers_by_year = {}
    for year in (2023, 2024, 2025):
        manifest = archive.files.pop(f"{snapshot.folder}partition_start={year}-01-01/manifest.txt")
        (url,) = manifest.decode().splitlines()
        key = url.removeprefix("s3://bucket/table/")
        assert re.fullmatch(
            rf"releases/[0-9a-f-]{{36}}/partition_start={year}-01-01/[0-9a-f-]{{36}}\.parquet", key
        )
        table = pq.read_table(io.BytesIO(archive.files.pop(key)))
        assert table.column_names == [column.name for column in DATASET.columns]
        tickers_by_year[year] = table["ticker"].to_pylist()

    assert tickers_by_year == {2023: ["IBM"], 2024: [], 2025: ["IBM", "MSFT"]}
    assert archive.files == {}


def test_manifests_are_written_after_all_parquet_files() -> None:
    archive = FakeArchive()

    write_release(DATASET, ROWS, archive)

    assert [key.split("/")[0] for key in archive.files] == ["releases"] * 3 + ["snapshots"] * 3


def test_releases_do_not_touch_each_other() -> None:
    archive = FakeArchive()

    first = write_release(DATASET, ROWS, archive)
    second = write_release(DATASET, ROWS, archive)

    assert first.folder != second.folder
    assert len(archive.files) == 12


def test_release_without_rows_is_rejected() -> None:
    with pytest.raises(ValueError, match="must have rows"):
        write_release(DATASET, [], FakeArchive())


def test_local_archive_does_not_overwrite(tmp_path: Path) -> None:
    archive = LocalArchive(tmp_path)
    archive.write_new("a/b.txt", b"first")

    with pytest.raises(FileExistsError):
        archive.write_new("a/b.txt", b"second")
    assert Path(archive.url("a/b.txt")).read_bytes() == b"first"
