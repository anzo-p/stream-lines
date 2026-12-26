import json
from collections.abc import Iterator
from datetime import date

import boto3
import jsonschema
import pytest
from botocore.stub import Stubber
from mypy_boto3_s3 import S3Client

from beacons.datasets import DATASETS_DIRECTORY
from beacons.share_counts import S3ShareCounts, newest_share_counts, share_counts_key
from beacons.statements import Row


def balance_sheet(
    ticker: str, fiscal_date: str, shares: float | None, period_type: str = "quarterly"
) -> Row:
    return {
        "ticker": ticker,
        "fiscalPeriodType": period_type,
        "fiscalDateEnding": date.fromisoformat(fiscal_date),
        "commonStockSharesOutstanding": shares,
    }


@pytest.fixture
def client() -> S3Client:
    return boto3.client(
        "s3", region_name="eu-north-1", aws_access_key_id="x", aws_secret_access_key="x"
    )


@pytest.fixture
def s3(client: S3Client) -> Iterator[Stubber]:
    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def test_each_company_gets_its_newest_quarterly_share_count() -> None:
    rows = [
        balance_sheet("NVDA", "2026-07-27", 2.44e10),
        balance_sheet("NVDA", "2026-10-26", 2.43e10),
        balance_sheet("NVDA", "2026-01-25", 2.45e10, period_type="annual"),
        balance_sheet("AAPL", "2026-09-27", None),
        balance_sheet("AAPL", "2026-06-28", 1.49e10),
    ]

    assert newest_share_counts(rows) == [
        {
            "ticker": "AAPL",
            "fiscalDateEnding": "2026-06-28",
            "commonStockSharesOutstanding": 1.49e10,
        },
        {
            "ticker": "NVDA",
            "fiscalDateEnding": "2026-10-26",
            "commonStockSharesOutstanding": 2.43e10,
        },
    ]


def test_a_company_without_a_positive_quarterly_count_has_no_row() -> None:
    rows = [
        balance_sheet("BRK.B", "2026-09-30", 0.0),
        balance_sheet("BRK.B", "2025-12-31", 2.2e9, period_type="annual"),
    ]

    assert newest_share_counts(rows) == []


def test_share_counts_are_written_as_the_schema_describes(client: S3Client, s3: Stubber) -> None:
    share_counts = newest_share_counts([balance_sheet("NVDA", "2026-10-26", 2.43e10)])
    schema = json.loads((DATASETS_DIRECTORY / "share-count.v1.schema.json").read_text())
    for share_count in share_counts:
        jsonschema.validate(share_count, schema, format_checker=jsonschema.FormatChecker())
    s3.add_response(
        "put_object",
        {},
        {
            "Bucket": "market-data",
            "Key": share_counts_key(),
            "Body": json.dumps(share_counts, separators=(",", ":")).encode("utf-8"),
            "ContentType": "application/json",
        },
    )

    S3ShareCounts("market-data", client).write(share_counts)


def test_the_key_comes_from_the_protocol() -> None:
    assert share_counts_key() == "beacons/company-share-counts.json"
