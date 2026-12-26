"""Each company's newest quarterly share count, which weighs Gather's cap-weight indexes."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from beacons.datasets import DATASETS_DIRECTORY
from beacons.statements import Row

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

SHARE_COUNTS = "company-share-counts"

ShareCount = dict[str, str | float]


def newest_share_counts(balance_sheets: Iterable[Row]) -> list[ShareCount]:
    newest: dict[str, tuple[date, float]] = {}
    for row in balance_sheets:
        ticker, fiscal_date, shares = (
            row["ticker"],
            row["fiscalDateEnding"],
            row["commonStockSharesOutstanding"],
        )
        if row["fiscalPeriodType"] != "quarterly" or not isinstance(shares, float) or shares <= 0:
            continue
        assert isinstance(ticker, str) and isinstance(fiscal_date, date)
        if ticker not in newest or fiscal_date > newest[ticker][0]:
            newest[ticker] = (fiscal_date, shares)
    return [
        {
            "ticker": ticker,
            "fiscalDateEnding": fiscal_date.isoformat(),
            "commonStockSharesOutstanding": shares,
        }
        for ticker, (fiscal_date, shares) in sorted(newest.items())
    ]


def share_counts_key(directory: Path = DATASETS_DIRECTORY) -> str:
    registry = json.loads((directory / "datasets.json").read_text(encoding="utf-8"))
    key: str = registry["datasets"][SHARE_COUNTS]["file"]["storage"]["key"]
    return key


class S3ShareCounts:
    """Keeps the share counts in S3 as one JSON array, replaced on each write."""

    def __init__(self, bucket: str, client: S3Client, key: str | None = None) -> None:
        self._bucket = bucket
        self._client = client
        self._key = key or share_counts_key()

    def write(self, share_counts: list[ShareCount]) -> None:
        self._client.put_object(
            Bucket=self._bucket,
            Key=self._key,
            Body=json.dumps(share_counts, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
        )
