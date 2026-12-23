from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from beacons.datasets import ATHENA_SECTION, DatasetError, load_dataset

Change = Callable[[dict[str, Any], dict[str, Any]], None]

INCOME_STATEMENTS = "company-income-statements"


def test_income_statements_are_described_for_parquet_and_glue() -> None:
    dataset = load_dataset(INCOME_STATEMENTS)

    assert dataset.database == "stream_lines_equity_research"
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


def test_balance_sheets_are_described_for_parquet_and_glue() -> None:
    dataset = load_dataset("company-balance-sheets")

    assert dataset.database == "stream_lines_equity_research"
    assert dataset.table == "company_balance_sheets"
    assert dataset.key == ("ticker", "fiscalPeriodType", "fiscalDateEnding")
    assert dataset.partition_property == "fiscalDateEnding"
    assert [column.property for column in dataset.columns if not column.nullable] == [
        "ticker",
        "company",
        "fiscalPeriodType",
        "fiscalDateEnding",
        "totalAssets",
        "totalShareholderEquity",
    ]


def test_cash_flows_are_described_for_parquet_and_glue() -> None:
    dataset = load_dataset("company-cash-flows")

    assert dataset.database == "stream_lines_equity_research"
    assert dataset.table == "company_cash_flows"
    assert dataset.key == ("ticker", "fiscalPeriodType", "fiscalDateEnding")
    assert dataset.partition_property == "fiscalDateEnding"
    assert [column.property for column in dataset.columns if not column.nullable] == [
        "ticker",
        "company",
        "fiscalPeriodType",
        "fiscalDateEnding",
        "operatingCashflow",
    ]


def change_column(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"][-1]["nullable"] = False


def change_glue_type(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"][-1]["glueType"] = "string"


def use_unknown_type(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["columns"][-1]["arrowType"] = "int64"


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


def add_property_rule(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    schema["properties"]["netIncome"]["minimum"] = 0


def add_schema_rule(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    schema["dependentRequired"] = {"ebit": ["ebitda"]}


def lengthen_text(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    schema["properties"]["ticker"]["minLength"] = 2


def change_owner(entry: dict[str, Any], schema: dict[str, Any]) -> None:
    entry[ATHENA_SECTION]["owner"] = "floorist"


@pytest.mark.parametrize(
    "change",
    [
        change_column,
        change_glue_type,
        use_unknown_type,
        remove_column,
        remove_description,
        make_optional,
        lengthen_comment,
        use_nullable_key,
        change_partition_period,
        change_partition_format,
        partition_by_text,
        remove_partition_key,
        add_property_rule,
        add_schema_rule,
        lengthen_text,
        change_owner,
    ],
)
def test_schema_and_columns_must_agree(
    changed_protocol: Callable[[Change], Path], change: Change
) -> None:
    directory = changed_protocol(change)

    with pytest.raises(DatasetError):
        load_dataset(INCOME_STATEMENTS, directory)


def test_formal_descriptions_are_annotations(changed_protocol: Callable[[Change], Path]) -> None:
    def describe_formally(entry: dict[str, Any], schema: dict[str, Any]) -> None:
        schema["formal"] = {"description": "1 row = 1 company × fiscal period"}
        schema["properties"]["netIncome"]["formal"] = {"description": "reportedCurrency units"}

    # Glue keeps the human descriptions: only Tug reads the formal ones.
    assert load_dataset(INCOME_STATEMENTS, changed_protocol(describe_formally)) == load_dataset(
        INCOME_STATEMENTS
    )


def test_unknown_dataset_is_rejected() -> None:
    with pytest.raises(DatasetError, match="no-such-dataset"):
        load_dataset("no-such-dataset")
