"""Command-line entry point for Beacons."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from beacons.alphavantage import AlphaVantageClient
from beacons.companies import load_companies, select_companies
from beacons.config import ConfigError, load_config
from beacons.ingest import ingest_alphavantage_fundamentals
from beacons.secrets import get_alphavantage_api_key
from beacons.storage import S3JsonWriter


def main(argv: Sequence[str] | None = None) -> int:
    """Run the application."""
    parser = argparse.ArgumentParser(prog="beacons")
    parser.add_argument("--config", help="Path to the ingestion YAML configuration file.")
    parser.add_argument(
        "--ticker",
        action="append",
        help="Fetch only this company from protocol/companies.yaml. Repeat for more. Default: all.",
    )
    args = parser.parse_args(argv)

    if args.config is None:
        return 0

    try:
        config = load_config(args.config)
        companies = load_companies()
        if args.ticker:
            companies = select_companies(companies, args.ticker)
        api_key = get_alphavantage_api_key(config.aws.secret_id, config.aws.region)
        source = AlphaVantageClient(api_key, base_url=config.alphavantage.base_url)
        writer = S3JsonWriter(
            config.aws.s3_bucket,
            config.aws.s3_prefix,
            region=config.aws.region,
        )
        ingest_alphavantage_fundamentals(config, companies, source=source, writer=writer)
    except ConfigError as error:
        parser.error(str(error))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
