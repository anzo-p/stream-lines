"""Writes the rows of a dataset to Parquet."""

from __future__ import annotations

from collections.abc import Sequence

import pyarrow as pa
import pyarrow.parquet as pq

from beacons.datasets import Dataset
from beacons.statements import Row

ARROW_TYPES = {"utf8": pa.string(), "float64": pa.float64(), "date32": pa.date32()}


def encode_parquet(dataset: Dataset, rows: Sequence[Row]) -> bytes:
    """Encode rows as a Parquet file with the columns of the dataset."""

    schema = pa.schema(
        [
            pa.field(column.name, ARROW_TYPES[column.arrow_type], nullable=column.nullable)
            for column in dataset.columns
        ]
    )
    arrays = [
        pa.array([row[column.property] for row in rows], type=ARROW_TYPES[column.arrow_type])
        for column in dataset.columns
    ]
    buffer = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_arrays(arrays, schema=schema), buffer, compression="zstd")
    encoded: bytes = buffer.getvalue().to_pybytes()
    return encoded
