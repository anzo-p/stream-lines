"""Command-line entry point for Beacons."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

import boto3

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import (
    Company,
    load_companies,
    pick_random_companies,
    select_companies,
)
from beacons.config import AppConfig, ConfigError, load_config
from beacons.datasets import Dataset, DatasetError, load_dataset
from beacons.glue import GlueTable, GlueTableError
from beacons.ingest import ingest_alphavantage_fundamentals
from beacons.publish import publish_statements
from beacons.release import write_release
from beacons.secrets import get_alphavantage_api_key
from beacons.statements import parse_statements
from beacons.storage import LocalArchive, S3Archive, S3JsonStore

INCOME_STATEMENTS = "company-income-statements"

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the application. Returns 1 if some data could not be fetched or published."""

    parser = _argument_parser()
    args = parser.parse_args(argv)
    if args.config is None:
        return 0
    _check_arguments(parser, args)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        config = load_config(args.config)
        dataset = load_dataset(INCOME_STATEMENTS)
        companies = load_companies()
        if args.ticker:
            selected = select_companies(companies, args.ticker)
        else:
            selected = pick_random_companies(
                companies, config.alphavantage.random_companies_per_run
            )
    except (ConfigError, DatasetError) as error:
        parser.error(str(error))

    if args.output:
        return 0 if _export(config, dataset, selected[0], args.output) else 1

    is_downloaded = args.publish_only or _download(config, selected)
    is_published = _publish(config, dataset, companies)
    return 0 if is_downloaded and is_published else 1


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beacons")
    parser.add_argument("--config", help="Path to the ingestion YAML configuration file.")
    parser.add_argument(
        "--ticker",
        action="append",
        help="Fetch only this company. Repeat for more. Default: random companies.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the income statements of one --ticker as Parquet to this new local folder, "
        "laid out as in S3. Nothing is written to S3 or Glue.",
    )
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="Fetch nothing. Rebuild the Parquet files and the Glue table from the JSON in S3.",
    )
    return parser


def _check_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.publish_only and (args.output or args.ticker):
        parser.error("--publish-only publishes all companies, without --ticker or --output.")
    if args.output:
        if len(args.ticker or []) != 1:
            parser.error("--output needs exactly one --ticker.")
        if args.output.exists() or not args.output.parent.is_dir():
            parser.error(f"--output must be a new folder in an existing one: {args.output}")


def _alphavantage(config: AppConfig) -> AlphaVantageClient:
    api_key = get_alphavantage_api_key(config.aws.region)
    return AlphaVantageClient(api_key, base_url=config.alphavantage.base_url)


def _raw_replies(config: AppConfig) -> S3JsonStore:
    client = boto3.session.Session(region_name=config.aws.region).client("s3")
    return S3JsonStore(config.aws.s3_bucket, config.aws.s3_prefix, client)


def _download(config: AppConfig, companies: Sequence[Company]) -> bool:
    logger.info("Fetching %s.", ", ".join(company.ticker for company in companies))
    result = ingest_alphavantage_fundamentals(
        config, companies, source=_alphavantage(config), writer=_raw_replies(config)
    )
    return result.is_complete


def _publish(config: AppConfig, dataset: Dataset, companies: Sequence[Company]) -> bool:
    session = boto3.session.Session(region_name=config.aws.region)
    archive = S3Archive(
        config.aws.s3_bucket, config.aws.parquet_prefix, dataset.table, session.client("s3")
    )
    try:
        return publish_statements(
            dataset,
            AlphaVantageFunction.INCOME_STATEMENT,
            companies,
            replies=_raw_replies(config),
            archive=archive,
            table=GlueTable(dataset, archive, session.client("glue")),
        )
    except GlueTableError as error:
        logger.error("%s", error)
        return False


def _export(config: AppConfig, dataset: Dataset, company: Company, output: Path) -> bool:
    logger.info("Fetching %s.", company.ticker)
    try:
        payload = _alphavantage(config).fetch(
            AlphaVantageFunction.INCOME_STATEMENT, company.alphavantage_symbol
        )
    except AlphaVantageError as error:
        logger.error("%s: %s", company.ticker, error)
        return False

    rows = parse_statements(dataset, company, payload)
    if not rows:
        logger.error("%s: no income statements to write.", company.ticker)
        return False

    folder = output / dataset.table
    write_release(dataset, rows, LocalArchive(folder))
    logger.info("Wrote %d income statements to %s.", len(rows), folder)
    return True


if __name__ == "__main__":
    raise SystemExit(main())
