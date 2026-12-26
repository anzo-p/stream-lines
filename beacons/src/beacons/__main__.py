"""Command-line entry point for Beacons."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Mapping, Sequence
from itertools import groupby
from pathlib import Path

from boto3.session import Session

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import (
    Company,
    load_companies,
    select_companies,
)
from beacons.config import Config, ConfigError, load_config
from beacons.datasets import Dataset, DatasetError
from beacons.glue import GlueTable, GlueTableError
from beacons.ingest import (
    StatementRequest,
    ingest_alphavantage_fundamentals,
    request_all,
    request_most_needed,
)
from beacons.publish import publish_statements
from beacons.release import write_release
from beacons.secrets import get_alphavantage_api_key
from beacons.share_counts import S3ShareCounts, newest_share_counts
from beacons.statements import load_statement_datasets, parse_statements
from beacons.storage import LocalArchive, S3Archive, S3RawReplies

FREE_CALLS_A_DAY = 25

RAW_PREFIX = "alphavantage"
PARQUET_PREFIX = "parquet"

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the application. Returns 1 if some data could not be fetched or published."""

    parser = _argument_parser()
    args = parser.parse_args(argv)
    if args.output:
        _check_output(parser, args.output, args.ticker or [])

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        config = load_config()
        datasets = load_statement_datasets()
        companies = load_companies()
        selected = select_companies(companies, args.ticker or [])
    except (ConfigError, DatasetError) as error:
        parser.error(str(error))

    session = Session(region_name=config.region)
    if args.output:
        return 0 if _export(session, datasets, selected[0], args.output) else 1

    functions = tuple(datasets)
    replies = _raw_replies(config, session)
    if args.publish_only:
        requests = []
    elif selected:
        requests = request_all(selected, functions)
    else:
        requests = request_most_needed(
            companies, functions, replies, args.calls or FREE_CALLS_A_DAY
        )

    is_downloaded = not requests or _download(session, requests, replies)
    is_published = _publish(config, session, datasets, companies)
    return 0 if is_downloaded and is_published else 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beacons")
    companies = parser.add_mutually_exclusive_group()
    companies.add_argument(
        "--calls",
        type=_positive_int,
        metavar="COUNT",
        help="Fetch this many statements: those never fetched first, then those with an "
        "incomplete newest report, then the oldest. "
        f"Default: {FREE_CALLS_A_DAY}, all that the free plan allows in a day.",
    )
    companies.add_argument(
        "--ticker",
        action="append",
        help="Fetch all statements of this company. Repeat for more.",
    )
    companies.add_argument(
        "--publish-only",
        action="store_true",
        help="Fetch nothing. Rebuild the Parquet files and the Glue table from the JSON in S3.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the statements of one --ticker as Parquet to this new local folder, "
        "laid out as in S3. Nothing is written to S3 or Glue.",
    )
    return parser


def _positive_int(text: str) -> int:
    if not text.isdecimal() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"must be a whole number above 0, not {text}")
    return int(text)


def _check_output(parser: argparse.ArgumentParser, output: Path, tickers: Sequence[str]) -> None:
    if len(tickers) != 1:
        parser.error("--output needs exactly one --ticker.")
    if output.exists() or not output.parent.is_dir():
        parser.error(f"--output must be a new folder in an existing one: {output}")


def _alphavantage(session: Session) -> AlphaVantageClient:
    return AlphaVantageClient(get_alphavantage_api_key(session))


def _raw_replies(config: Config, session: Session) -> S3RawReplies:
    return S3RawReplies(config.bucket, RAW_PREFIX, session.client("s3"))


def _download(
    session: Session, requests: Sequence[StatementRequest], replies: S3RawReplies
) -> bool:
    for company, company_requests in groupby(requests, key=lambda request: request.company):
        statements = ", ".join(request.function.value for request in company_requests)
        logger.info("To fetch for %s: %s", company.ticker, statements)
    return ingest_alphavantage_fundamentals(
        requests, source=_alphavantage(session), replies=replies
    ).is_complete


def _publish(
    config: Config,
    session: Session,
    datasets: Mapping[AlphaVantageFunction, Dataset],
    companies: Sequence[Company],
) -> bool:
    are_published = []
    for function, dataset in datasets.items():
        archive = S3Archive(config.bucket, PARQUET_PREFIX, dataset.table, session.client("s3"))
        try:
            publication = publish_statements(
                dataset,
                function,
                companies,
                replies=_raw_replies(config, session),
                archive=archive,
                table=GlueTable(dataset, archive, session.client("glue")),
            )
            if function == AlphaVantageFunction.BALANCE_SHEET and publication.rows:
                share_counts = newest_share_counts(publication.rows)
                S3ShareCounts(config.bucket, session.client("s3")).write(share_counts)
                logger.info("Wrote the share counts of %d companies.", len(share_counts))
            is_published = publication.is_complete
        except GlueTableError as error:
            logger.error("%s", error)
            is_published = False
        are_published.append(is_published)
    return all(are_published)


def _export(
    session: Session,
    datasets: Mapping[AlphaVantageFunction, Dataset],
    company: Company,
    output: Path,
) -> bool:
    logger.info("Fetching %s.", company.ticker)
    client = _alphavantage(session)
    for function, dataset in datasets.items():
        try:
            payload = client.fetch(function, company.alphavantage_symbol)
        except AlphaVantageError as error:
            logger.error("%s: %s", company.ticker, error)
            return False

        rows = parse_statements(dataset, company, payload)
        if not rows:
            logger.error("%s: no statements to write to %s.", company.ticker, dataset.table)
            return False

        folder = output / dataset.table
        write_release(dataset, rows, LocalArchive(folder))
        logger.info("Wrote %d rows to %s.", len(rows), folder)
    return True


if __name__ == "__main__":
    raise SystemExit(main())
