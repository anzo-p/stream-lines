import io
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from beacons.datasets import load_dataset
from beacons.parquet import encode_parquet, write_new_file
from beacons.statements import Row

DATASET = load_dataset("company-income-statements")


def row(**changes: str | float | date | None) -> Row:
    values: Row = {column.property: None for column in DATASET.columns}
    return {
        **values,
        "ticker": "IBM",
        "company": "IBM Corp.",
        "fiscalPeriodType": "annual",
        "fiscalDateEnding": date(2025, 12, 31),
        "totalRevenue": 67536000000.0,
        "netIncome": 10593000000.0,
        **changes,
    }


def test_parquet_has_the_columns_of_the_dataset() -> None:
    schema = pq.read_schema(io.BytesIO(encode_parquet(DATASET, [row()])))

    assert [(field.name, field.nullable) for field in schema] == [
        (column.name, column.nullable) for column in DATASET.columns
    ]
    assert schema.field("fiscal_date_ending").type == pa.date32()
    assert schema.field("total_revenue").type == pa.float64()
    assert schema.field("reported_currency").type == pa.string()


def test_parquet_keeps_the_values() -> None:
    rows = [row(), row(fiscalDateEnding=date(2024, 12, 31), ebit=-1.5, reportedCurrency="USD")]

    table = pq.read_table(io.BytesIO(encode_parquet(DATASET, rows)))

    assert table.to_pylist() == [
        {column.name: values[column.property] for column in DATASET.columns} for values in rows
    ]


def test_parquet_rejects_null_in_a_column_that_must_have_values() -> None:
    with pytest.raises(pa.ArrowInvalid, match="net_income"):
        encode_parquet(DATASET, [row(netIncome=None)])


def test_existing_file_is_not_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "ibm.parquet"
    write_new_file(path, b"first")

    with pytest.raises(FileExistsError):
        write_new_file(path, b"second")
    assert path.read_bytes() == b"first"
