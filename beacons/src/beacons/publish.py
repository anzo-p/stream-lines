"""Rebuilds a table from the raw replies of Alpha Vantage and lets Athena read it."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Protocol

from beacons.alphavantage import AlphaVantageFunction
from beacons.companies import Company
from beacons.datasets import Dataset
from beacons.release import Archive, Snapshot, write_release
from beacons.statements import Row, parse_statements
from beacons.storage import RawReplies

logger = logging.getLogger(__name__)


class Table(Protocol):
    """The table that selects which snapshot Athena reads."""

    def current_version(self) -> str | None: ...

    def select(self, snapshot: Snapshot, replaced_version: str | None) -> None: ...


def publish_statements(
    dataset: Dataset,
    function: AlphaVantageFunction,
    companies: Sequence[Company],
    *,
    replies: RawReplies,
    archive: Archive,
    table: Table,
) -> bool:
    """Publish the statements of every company that has a stored reply.

    Returns False if a company had to be left out, or if there was nothing to publish.
    """

    # Read before the replies, so that a run with older replies can not replace a newer table.
    replaced_version = table.current_version()

    stored_tickers = replies.stored_at(function).keys()
    if unlisted_tickers := stored_tickers - {company.ticker for company in companies}:
        logger.warning(
            "Left out, not in protocol/companies.yaml: %s", ", ".join(sorted(unlisted_tickers))
        )

    rows: list[Row] = []
    unusable_tickers: list[str] = []
    stored_companies = [company for company in companies if company.ticker in stored_tickers]
    for company in stored_companies:
        company_rows = parse_statements(dataset, company, replies.read(function, company.ticker))
        rows.extend(company_rows)
        if not company_rows:
            unusable_tickers.append(company.ticker)

    if unusable_tickers:
        logger.error("Left out, no usable statements: %s", ", ".join(unusable_tickers))
    if not rows:
        logger.error("Nothing to publish to %s.", dataset.table)
        return False

    table.select(write_release(dataset, rows, archive), replaced_version)
    logger.info(
        "Published %d rows of %d companies to %s.%s.",
        len(rows),
        len(stored_companies) - len(unusable_tickers),
        dataset.database,
        dataset.table,
    )
    return not unusable_tickers
