"""Work the known answers out with DuckDB from the Parquet files that Glue currently serves."""

from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import duckdb

from tug.aws.glue import get_tables
from tug.model_context.catalog import Catalog

from .questions import Question

# Each view's dataset and the first partition it reads. No question reads older partitions.
VIEWS = {
    "prices": ("securities-semi-hourly-prices", "2026-01-01"),
    "securities_daily": ("securities-daily-change-regular-hours", "2026-01-01"),
    "index_daily": ("index-daily-change-regular-hours-cap-weight", "2026-01-01"),
    "income": ("company-income-statements", "2024-01-01"),
    "balance": ("company-balance-sheets", "2024-01-01"),
    "cash_flows": ("company-cash-flows", "2024-01-01"),
}


def known_answers(
    questions: Iterable[Question], catalog: Catalog, glue: Any, s3: Any, cache: Path
) -> dict[str, list[tuple[Any, ...]] | None]:
    with duckdb.connect() as connection:
        connection.execute("SET TimeZone = 'America/New_York'")
        for view, (dataset_id, first_partition) in VIEWS.items():
            name = catalog.dataset(dataset_id).name
            table = get_tables(glue, catalog.database, [name])[name]
            if table is None:
                raise RuntimeError(f"Glue has no table {catalog.database}.{name}")
            location = table["StorageDescriptor"]["Location"]
            files = _published_files(s3, location, first_partition, cache)
            connection.read_parquet([str(file) for file in files]).create_view(view)

        answers: dict[str, list[tuple[Any, ...]] | None] = {}
        for question in questions:
            if question.sql is None:
                answers[question.id] = None
                continue
            rows = connection.execute(question.sql).fetchall()
            if not rows or any(value is None for row in rows for value in row):
                raise RuntimeError(f"The data has no answer to {question.id}: {rows}")
            answers[question.id] = rows
        return answers


def _published_files(s3: Any, snapshot: str, first_partition: str, cache: Path) -> list[Path]:
    """Download the files in the snapshot's manifests. Published files never change."""
    bucket, prefix = _bucket_and_key(snapshot)
    files = []
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix, StartAfter=f"{prefix}partition_start={first_partition}"
    ):
        for manifest in page.get("Contents", []):
            body = s3.get_object(Bucket=bucket, Key=manifest["Key"])["Body"].read().decode()
            for uri in body.split():
                source_bucket, key = _bucket_and_key(uri)
                file = cache / key
                if not file.exists():
                    file.parent.mkdir(parents=True, exist_ok=True)
                    partial = file.with_suffix(".partial")
                    s3.download_file(source_bucket, key, str(partial))
                    partial.rename(file)
                files.append(file)
    return files


def _bucket_and_key(uri: str) -> tuple[str, str]:
    parts = urlsplit(uri)
    return parts.netloc, parts.path.lstrip("/")
