"""Writes a table as a new release, in the same layout as the tables of Floorist.

releases/{id}/partition_start={year}-01-01/{file}.parquet  the rows of one year
snapshots/{id}/partition_start={year}-01-01/manifest.txt   where that Parquet file is

Athena reads the snapshot that the Glue table selects, so an unfinished release is never read.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol
from uuid import uuid4

from beacons.datasets import PARTITION_KEY, Dataset
from beacons.parquet import encode_parquet
from beacons.statements import Row

SNAPSHOTS_FOLDER = "snapshots/"


class Archive(Protocol):
    """Storage for the files of one table."""

    def url(self, key: str) -> str: ...

    def write_new(self, key: str, content: bytes) -> None: ...


@dataclass(frozen=True)
class Snapshot:
    """A complete release, ready to be selected by the Glue table."""

    folder: str
    first_partition: date
    last_partition: date


def write_release(dataset: Dataset, rows: Sequence[Row], archive: Archive) -> Snapshot:
    """Write all rows of a table, with one Parquet file for each year from the first to the last."""

    if not rows:
        raise ValueError("A release must have rows.")

    rows_by_year: defaultdict[int, list[Row]] = defaultdict(list)
    for row in sorted(rows, key=lambda row: [str(row[name]) for name in dataset.key]):
        partition_date = row[dataset.partition_property]
        assert isinstance(partition_date, date)
        rows_by_year[partition_date.year].append(row)

    release_id = uuid4()
    snapshot_folder = f"{SNAPSHOTS_FOLDER}{release_id}/"
    partitions = [date(year, 1, 1) for year in range(min(rows_by_year), max(rows_by_year) + 1)]
    parquet_keys = {}

    for partition in partitions:
        folder = f"releases/{release_id}/{PARTITION_KEY['name']}={partition}"
        parquet_keys[partition] = f"{folder}/{uuid4()}.parquet"
        content = encode_parquet(dataset, rows_by_year[partition.year])
        archive.write_new(parquet_keys[partition], content)

    for partition, parquet_key in parquet_keys.items():
        manifest_key = f"{snapshot_folder}{PARTITION_KEY['name']}={partition}/manifest.txt"
        archive.write_new(manifest_key, f"{archive.url(parquet_key)}\n".encode())

    return Snapshot(snapshot_folder, partitions[0], partitions[-1])
