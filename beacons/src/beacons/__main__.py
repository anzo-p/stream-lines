"""Command-line entry point for Beacons."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Sequence
from pathlib import Path

from beacons.alphavantage import AlphaVantageClient, AlphaVantageError, AlphaVantageFunction
from beacons.companies import (
    Company,
    load_companies,
    pick_random_companies,
    select_companies,
)
from beacons.config import ConfigError, load_config
from beacons.datasets import load_dataset
from beacons.ingest import ingest_alphavantage_fundamentals
from beacons.release import write_release
from beacons.secrets import get_alphavantage_api_key
from beacons.statements import parse_statements
from beacons.storage import LocalArchive, S3JsonWriter

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the application. Returns 1 if some data could not be fetched."""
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
        "laid out as in S3. Nothing is written to S3.",
    )
    args = parser.parse_args(argv)

    if args.config is None:
        return 0

    if args.output:
        if len(args.ticker or []) != 1:
            parser.error("--output needs exactly one --ticker.")
        if args.output.exists() or not args.output.parent.is_dir():
            parser.error(f"--output must be a new folder in an existing one: {args.output}")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    try:
        config = load_config(args.config)
        companies = load_companies()
        if args.ticker:
            companies = select_companies(companies, args.ticker)
        else:
            companies = pick_random_companies(
                companies, config.alphavantage.random_companies_per_run
            )
        logger.info("Fetching %s.", ", ".join(company.ticker for company in companies))
        api_key = get_alphavantage_api_key(config.aws.secret_id, config.aws.region)
        source = AlphaVantageClient(api_key, base_url=config.alphavantage.base_url)
        if args.output:
            return _export_income_statements(companies[0], source, args.output)
        writer = S3JsonWriter(
            config.aws.s3_bucket,
            config.aws.s3_prefix,
            region=config.aws.region,
        )
        result = ingest_alphavantage_fundamentals(config, companies, source=source, writer=writer)
    except ConfigError as error:
        parser.error(str(error))

    return 0 if result.is_complete else 1


def _export_income_statements(company: Company, source: AlphaVantageClient, output: Path) -> int:
    dataset = load_dataset("company-income-statements")
    try:
        payload = source.fetch(AlphaVantageFunction.INCOME_STATEMENT, company.alphavantage_symbol)
    except AlphaVantageError as error:
        logger.error("%s: %s", company.ticker, error)
        return 1

    rows = parse_statements(dataset, company, payload)
    if not rows:
        logger.error("%s: no income statements to write.", company.ticker)
        return 1

    folder = output / dataset.table
    write_release(dataset, rows, LocalArchive(folder))
    logger.info("Wrote %d income statements to %s.", len(rows), folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
