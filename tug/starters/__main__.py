"""Fill protocol/conversations/starters.json up to the numbers wanted: python -m starters fill"""

import argparse
from datetime import datetime, timezone

import boto3

from tug.aws.glue import get_tables
from tug.model_context.catalog import load_catalog
from tug.model_context.context import describe_measures, describe_tables
from tug.model_context.data_description import describe_data, load_companies
from tug.model_context.publication import published_partitions
from tug.models import bedrock_models

from .pool import STARTERS_FILE, fill, load, renew, save
from .writer import StarterWriter


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m starters")
    parser.add_argument("command", choices=["fill", "renew"])
    parser.add_argument("--percent", type=int, default=15, help="renew: oldest share to replace")
    parser.add_argument("--model", default="default", help="the model that writes them")
    parser.add_argument(
        "--check",
        action="store_true",
        help="keep only starters Tug answers with the work of their level; each costs an answer",
    )
    options = parser.parse_args()
    models = bedrock_models()
    if options.model not in models:
        parser.error(f"unknown model {options.model}, choose from {sorted(models)}")

    pool = load()
    if options.command == "renew":
        print(f"Dropped the oldest {renew(pool, options.percent)} starters.")

    catalog = load_catalog()
    glue_tables = get_tables(
        boto3.client("glue"), catalog.database, [table.name for table in catalog.tables]
    )
    data = describe_data(
        describe_tables(catalog, published_partitions(catalog, glue_tables), "human"),
        describe_measures(catalog, "human"),
        load_companies(),
        datetime.now(timezone.utc).date(),
    )
    writer = StarterWriter(boto3.client("bedrock-runtime"), models[options.model], data)
    check = None
    if options.check:
        from .check import tug_check  # Starts Tug, which only the check needs.

        check = tug_check()

    try:
        added = fill(pool, writer, check)
    finally:
        save(pool)
    print(f"Added {added} starters to {STARTERS_FILE}. git diff shows them.")


if __name__ == "__main__":
    main()
