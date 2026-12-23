"""Print the tables and measures as the model reads them in a description style, with the size of
each style: python -m descriptions formal"""

import argparse
import sys
from typing import get_args

import boto3

from tug.aws.glue import get_tables
from tug.model_context.catalog import DescriptionStyle, load_catalog
from tug.model_context.context import describe_measures, describe_tables
from tug.model_context.publication import published_partitions


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m descriptions")
    parser.add_argument("style", choices=get_args(DescriptionStyle))
    options = parser.parse_args()

    catalog = load_catalog()
    glue_tables = get_tables(
        boto3.client("glue"), catalog.database, [table.name for table in catalog.tables]
    )
    published = published_partitions(catalog, glue_tables)

    def described(style: DescriptionStyle) -> str:
        measures = describe_measures(catalog, style)
        return "\n\n".join([*describe_tables(catalog, published, style), *filter(None, [measures])])

    print(described(options.style))
    sizes = (
        f"{len(described(style)):,} characters {style}" for style in get_args(DescriptionStyle)
    )
    print(", ".join(sizes), file=sys.stderr)


if __name__ == "__main__":
    main()
