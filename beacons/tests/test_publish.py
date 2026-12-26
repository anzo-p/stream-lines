from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from beacons.alphavantage import AlphaVantageFunction
from beacons.companies import Company
from beacons.datasets import load_dataset
from beacons.glue import GlueTableError
from beacons.publish import Publication, publish_statements
from beacons.release import Snapshot

DATASET = load_dataset("company-income-statements")
IBM = Company(name="IBM", ticker="IBM", alphavantage_symbol="IBM")
BERKSHIRE = Company(name="Berkshire", ticker="BRK.B", alphavantage_symbol="BRK-B")
APPLE = Company(name="Apple", ticker="AAPL", alphavantage_symbol="AAPL")


def reply(*years: int) -> dict[str, Any]:
    reports = [
        {"fiscalDateEnding": f"{year}-12-31", "totalRevenue": "2", "netIncome": "1"}
        for year in years
    ]
    return {"annualReports": reports, "quarterlyReports": []}


class Storage:
    """Stands in for S3 and Glue, and records the order of the steps."""

    def __init__(self, replies: dict[str, Any], version: str | None = "7") -> None:
        self.replies = replies
        self.version = version
        self.steps: list[str] = []
        self.selected: tuple[Snapshot, str | None] | None = None

    def current_version(self) -> str | None:
        self.steps.append("read table version")
        return self.version

    def stored_at(self, function: AlphaVantageFunction) -> dict[str, datetime]:
        assert function == AlphaVantageFunction.INCOME_STATEMENT
        return dict.fromkeys(self.replies, datetime(2026, 12, 13, tzinfo=UTC))

    def read(self, function: AlphaVantageFunction, ticker: str) -> Any:
        self.steps.append("read reply")
        return self.replies[ticker]

    def write(
        self, function: AlphaVantageFunction, ticker: str, payload: Mapping[str, Any]
    ) -> None:
        raise AssertionError("Publishing must not change the replies.")

    def url(self, key: str) -> str:
        return key

    def write_new(self, key: str, content: bytes) -> None:
        self.steps.append("write file")

    def select(self, snapshot: Snapshot, replaced_version: str | None) -> None:
        self.steps.append("select snapshot")
        self.selected = (snapshot, replaced_version)


def publish(storage: Storage) -> Publication:
    return publish_statements(
        DATASET,
        AlphaVantageFunction.INCOME_STATEMENT,
        [IBM, BERKSHIRE, APPLE],
        replies=storage,
        archive=storage,
        table=storage,
    )


def test_every_stored_company_is_published(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    storage = Storage({"IBM": reply(2024, 2025), "BRK.B": reply(2025)})

    publication = publish(storage)

    assert publication.is_complete
    assert sorted(str(row["ticker"]) for row in publication.rows) == ["BRK.B", "IBM", "IBM"]
    assert storage.selected is not None
    snapshot, replaced_version = storage.selected
    assert (snapshot.first_partition.year, snapshot.last_partition.year) == (2024, 2025)
    assert replaced_version == "7"
    assert list(dict.fromkeys(storage.steps)) == [
        "read table version",
        "read reply",
        "write file",
        "select snapshot",
    ]
    assert "Published 3 rows of 2 companies" in caplog.messages[-1]


def test_unusable_reply_is_logged_and_the_rest_is_published(
    caplog: pytest.LogCaptureFixture,
) -> None:
    storage = Storage({"IBM": reply(2025), "AAPL": reply()})

    assert not publish(storage).is_complete

    assert storage.selected is not None
    assert "Left out, no usable statements: AAPL" in caplog.messages


def test_reply_of_an_unlisted_company_is_left_out(caplog: pytest.LogCaptureFixture) -> None:
    storage = Storage({"IBM": reply(2025), "OLD": reply(2025)})

    assert publish(storage).is_complete

    assert storage.steps.count("read reply") == 1
    assert "Left out, not in protocol/companies.yaml: OLD" in caplog.messages


@pytest.mark.parametrize("replies", [{}, {"IBM": reply()}])
def test_table_is_kept_when_there_is_nothing_to_publish(replies: dict[str, Any]) -> None:
    storage = Storage(replies)

    assert not publish(storage).is_complete
    assert storage.selected is None
    assert "write file" not in storage.steps


def test_nothing_is_written_when_the_table_is_not_ours(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = Storage({"IBM": reply(2025)})

    def refuse() -> str | None:
        raise GlueTableError("not ours")

    monkeypatch.setattr(storage, "current_version", refuse)

    with pytest.raises(GlueTableError):
        publish(storage)
    assert storage.steps == []
