import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from beacons.datasets import ATHENA_SECTION, JSON_SCHEMA_DIRECTORY, DatasetError, load_dataset

INCOME_STATEMENTS = "company-income-statements"


def test_income_statements_are_described_for_parquet_and_glue() -> None:
    dataset = load_dataset(INCOME_STATEMENTS)

    assert dataset.database == "stream_lines_market_data"
    assert dataset.table == "company_income_statements"
    assert dataset.key == ("ticker", "fiscalPeriodType", "fiscalDateEnding")
    assert dataset.partition_property == "fiscalDateEnding"
    assert [column.property for column in dataset.columns if not column.nullable] == [
        "ticker",
        "company",
        "fiscalPeriodType",
        "fiscalDateEnding",
        "totalRevenue",
        "netIncome",
    ]


def change_column(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"][-1]["nullable"] = False


def change_glue_type(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"][-1]["glueType"] = "string"


def remove_column(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"].pop()


def remove_description(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    del schema["properties"]["netIncome"]["description"]


def make_optional(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    schema["required"].remove("netIncome")


def lengthen_comment(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    schema["properties"]["netIncome"]["description"] = "x" * 256


def use_nullable_key(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry["key"] = ["reportedCurrency"]


def change_partition_period(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["partitionPeriod"] = "P1M"


def change_partition_format(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["partitionKeys"][0]["format"] = "yyyy"


def partition_by_text(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["partitionKeys"][0]["property"] = "ticker"


def remove_partition_key(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["partitionKeys"] = []


def change_owner(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["owner"] = "floorist"


@pytest.mark.parametrize(
    "change",
    [
        change_column,
        change_glue_type,
        remove_column,
        remove_description,
        make_optional,
        lengthen_comment,
        use_nullable_key,
        change_partition_period,
        change_partition_format,
        partition_by_text,
        remove_partition_key,
        change_owner,
    ],
)
def test_schema_and_columns_must_agree(
    tmp_path: Path, change: Callable[[dict[str, Any], dict[str, Any]], None]
) -> None:
    registry = json.loads((JSON_SCHEMA_DIRECTORY / "datasets.json").read_text(encoding="utf-8"))
    entry = registry["datasets"][INCOME_STATEMENTS]
    shutil.copy(JSON_SCHEMA_DIRECTORY / entry["schema"], tmp_path)
    schema_path = tmp_path / entry["schema"]
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    change(entry, schema)
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    (tmp_path / "datasets.json").write_text(json.dumps(registry), encoding="utf-8")

    with pytest.raises(DatasetError):
        load_dataset(INCOME_STATEMENTS, tmp_path)


def test_unknown_dataset_is_rejected() -> None:
    with pytest.raises(DatasetError, match="no-such-dataset"):
        load_dataset("no-such-dataset")
