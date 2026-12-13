"""Rebuilds a table from the raw replies of Alpha Vantage and lets Athena read it."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, Protocol

from beacons.alphavantage import AlphaVantageFunction
from beacons.companies import Company
from beacons.datasets import Dataset
from beacons.release import Archive, Snapshot, write_release
from beacons.statements import Row, parse_statements

logger = logging.getLogger(__name__)


class RawReplies(Protocol):
    """The stored replies, one file per company in the folder of each endpoint."""

    def file_names(self, folder: str) -> set[str]: ...

    def read_json(self, key_parts: tuple[str, ...]) -> Any: ...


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

    files = {f"{company.ticker}.json": company for company in companies}
    stored_files = replies.file_names(function.value)
    if unknown_files := stored_files - files.keys():
        logger.warning(
            "Left out, not in protocol/companies.yaml: %s", ", ".join(sorted(unknown_files))
        )

    rows: list[Row] = []
    published_tickers: list[str] = []
    unusable_tickers: list[str] = []
    for file_name, company in files.items():
        if file_name not in stored_files:
            continue
        payload = replies.read_json((function.value, file_name))
        company_rows = parse_statements(dataset, company, payload)
        rows.extend(company_rows)
        (published_tickers if company_rows else unusable_tickers).append(company.ticker)

    if unusable_tickers:
        logger.error("Left out, no usable statements: %s", ", ".join(unusable_tickers))
    if not rows:
        logger.error("Nothing to publish to %s.", dataset.table)
        return False

    table.select(write_release(dataset, rows, archive), replaced_version)
    logger.info(
        "Published %d rows of %d companies to %s.%s.",
        len(rows),
        len(published_tickers),
        dataset.database,
        dataset.table,
    )
    return not unusable_tickers
