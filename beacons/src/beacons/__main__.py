"""Command-line entry point for Beacons."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

from boto3.session import Session

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import (
    Company,
    load_companies,
    pick_random_companies,
    select_companies,
)
from beacons.config import Config, ConfigError, load_config
from beacons.datasets import Dataset, DatasetError
from beacons.glue import GlueTable, GlueTableError
from beacons.ingest import ingest_alphavantage_fundamentals
from beacons.publish import publish_statements
from beacons.release import write_release
from beacons.secrets import get_alphavantage_api_key
from beacons.statements import (
    DATASET_IDS_BY_FUNCTION,
    load_statement_datasets,
    parse_statements,
)
from beacons.storage import LocalArchive, S3Archive, S3JsonStore

FREE_CALLS_A_DAY = 25
DEFAULT_RANDOM_COMPANIES = FREE_CALLS_A_DAY // len(DATASET_IDS_BY_FUNCTION)

RAW_PREFIX = "alphavantage"
PARQUET_PREFIX = "parquet"

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the application. Returns 1 if some data could not be fetched or published."""

    parser = _argument_parser()
    args = parser.parse_args(argv)
    _check_arguments(parser, args)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        config = load_config()
        datasets = load_statement_datasets()
        companies = load_companies()
        if args.ticker:
            selected = select_companies(companies, args.ticker)
        else:
            selected = pick_random_companies(companies, args.random or DEFAULT_RANDOM_COMPANIES)
    except (ConfigError, DatasetError) as error:
        parser.error(str(error))

    session = Session(region_name=config.region)
    if args.output:
        return 0 if _export(session, datasets, selected[0], args.output) else 1

    is_downloaded = args.publish_only or _download(config, session, tuple(datasets), selected)
    is_published = _publish(config, session, datasets, companies)
    return 0 if is_downloaded and is_published else 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beacons")
    parser.add_argument(
        "--random",
        type=_positive_int,
        metavar="COUNT",
        help=f"Fetch this many random companies. Default: {DEFAULT_RANDOM_COMPANIES}, "
        "which takes all the calls that the free plan allows in a day.",
    )
    parser.add_argument(
        "--ticker",
        action="append",
        help="Fetch this company instead of random ones. Repeat for more.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the statements of one --ticker as Parquet to this new local folder, "
        "laid out as in S3. Nothing is written to S3 or Glue.",
    )
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="Fetch nothing. Rebuild the Parquet files and the Glue table from the JSON in S3.",
    )
    return parser


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _check_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.publish_only and (args.random or args.ticker or args.output):
        parser.error("--publish-only takes no other option. It publishes all companies.")
    if args.random and args.ticker:
        parser.error("Use either --random or --ticker.")
    if args.output:
        if len(args.ticker or []) != 1:
            parser.error("--output needs exactly one --ticker.")
        if args.output.exists() or not args.output.parent.is_dir():
            parser.error(f"--output must be a new folder in an existing one: {args.output}")


def _alphavantage(session: Session) -> AlphaVantageClient:
    return AlphaVantageClient(get_alphavantage_api_key(session))


def _raw_replies(config: Config, session: Session) -> S3JsonStore:
    return S3JsonStore(config.bucket, RAW_PREFIX, session.client("s3"))


def _download(
    config: Config,
    session: Session,
    functions: Sequence[AlphaVantageFunction],
    companies: Sequence[Company],
) -> bool:
    logger.info("Fetching %s.", ", ".join(company.ticker for company in companies))
    result = ingest_alphavantage_fundamentals(
        companies,
        functions,
        source=_alphavantage(session),
        writer=_raw_replies(config, session),
    )
    return result.is_complete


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
            is_published = publish_statements(
                dataset,
                function,
                companies,
                replies=_raw_replies(config, session),
                archive=archive,
                table=GlueTable(dataset, archive, session.client("glue")),
            )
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
