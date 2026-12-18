import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from beacons.companies import Company
from beacons.datasets import (
    ATHENA_SECTION,
    JSON_SCHEMA_DIRECTORY,
    OWNER,
    DatasetError,
    load_dataset,
)
from beacons.statements import (
    DATASET_IDS_BY_FUNCTION,
    Row,
    load_statement_datasets,
    parse_statements,
)

Change = Callable[[dict[str, Any], dict[str, Any]], None]

DATASET = load_dataset("company-income-statements")
IBM = Company(name="IBM Corp.", ticker="IBM", alphavantage_symbol="IBM")


def report(**changes: Any) -> dict[str, Any]:
    """The annual report of IBM for 2025, as Alpha Vantage returns it."""

    return {
        "fiscalDateEnding": "2025-12-31",
        "reportedCurrency": "USD",
        "grossProfit": "39297000000",
        "totalRevenue": "67536000000",
        "costOfRevenue": "28239000000",
        "costofGoodsAndServicesSold": "28239000000",
        "operatingIncome": "12492000000",
        "sellingGeneralAndAdministrative": "17012000000",
        "researchAndDevelopment": "8316000000",
        "operatingExpenses": "26805000000",
        "investmentIncomeNet": "None",
        "netInterestIncome": "-1290000000",
        "interestIncome": "645000000",
        "interestExpense": "1935000000",
        "nonInterestIncome": "None",
        "otherNonOperatingIncome": "None",
        "depreciation": "None",
        "depreciationAndAmortization": "5021000000",
        "incomeBeforeTax": "10328000000",
        "incomeTaxExpense": "-242000000",
        "interestAndDebtExpense": "None",
        "netIncomeFromContinuingOperations": "10571000000",
        "comprehensiveIncomeNetOfTax": "None",
        "ebit": "12263000000",
        "ebitda": "17284000000",
        "netIncome": "10593000000",
        **changes,
    }


def parse(annual: Any, quarterly: Any = ()) -> list[Row]:
    reports = {"annualReports": annual, "quarterlyReports": list(quarterly)}
    return parse_statements(DATASET, IBM, {"symbol": "IBM", **reports})


def assert_conforms_to_shared_schema(
    row: Row, schema_name: str = "income-statement.v1.schema.json"
) -> None:
    schema_path = JSON_SCHEMA_DIRECTORY / schema_name
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    as_json = json.loads(json.dumps(row, default=date.isoformat))
    assert [error.message for error in validator.iter_errors(as_json)] == []


def test_reports_become_rows_of_the_shared_schema(caplog: pytest.LogCaptureFixture) -> None:
    rows = parse([report()], [report(), report(fiscalDateEnding="2025-09-30")])

    assert [(row["fiscalPeriodType"], row["fiscalDateEnding"]) for row in rows] == [
        ("annual", date(2025, 12, 31)),
        ("quarterly", date(2025, 12, 31)),
        ("quarterly", date(2025, 9, 30)),
    ]
    assert rows[0]["ticker"] == "IBM"
    assert rows[0]["company"] == "IBM Corp."
    assert rows[0]["costOfGoodsAndServicesSold"] == 28239000000.0
    assert rows[0]["incomeTaxExpense"] == -242000000.0
    assert rows[0]["depreciation"] is None
    for row in rows:
        assert_conforms_to_shared_schema(row)
    assert caplog.messages == []


@pytest.mark.parametrize("field", ["totalRevenue", "netIncome", "fiscalDateEnding"])
@pytest.mark.parametrize("value", ["None", "", None, "unknown"])
def test_report_without_an_essential_value_is_skipped(
    caplog: pytest.LogCaptureFixture, field: str, value: str | None
) -> None:
    rows = parse([report(**{field: value}), report(fiscalDateEnding="2024-12-31")])

    assert [row["fiscalDateEnding"] for row in rows] == [date(2024, 12, 31)]
    assert [record.levelname for record in caplog.records] == ["ERROR"]
    assert f"IBM: report skipped, {field}" in caplog.text


@pytest.mark.parametrize("value", ["12.5%", "1,000", "nan", "inf", "1_000"])
def test_unreadable_amount_becomes_null(caplog: pytest.LogCaptureFixture, value: str) -> None:
    (row,) = parse([report(ebit=value)])

    assert row["ebit"] is None
    assert_conforms_to_shared_schema(row)
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "IBM: ebit is not a number, stored as null" in caplog.text
    assert value in caplog.text


def test_changed_fields_are_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    reports = [report(fiscalDateEnding=f"{year}-12-31", newField="1") for year in range(2000, 2020)]
    for changed in reports:
        del changed["ebitda"]

    rows = parse(reports)

    assert len(rows) == 20
    assert all(row["ebitda"] is None and "newField" not in row for row in rows)
    for row in rows:
        assert_conforms_to_shared_schema(row)
    assert len(caplog.messages) == 2
    assert "ebitda is not in the report, stored as null. Reports: 20" in caplog.text
    assert "newField is ignored, the schema does not have it. Reports: 20" in caplog.text


def test_repeated_period_is_kept_once(caplog: pytest.LogCaptureFixture) -> None:
    (row,) = parse([report(netIncome="1"), report(netIncome="2")])

    assert row["netIncome"] == 1.0
    assert "its period is repeated" in caplog.text


@pytest.mark.parametrize("annual", [None, "None", {}])
def test_missing_list_of_reports_keeps_the_other(
    caplog: pytest.LogCaptureFixture, annual: Any
) -> None:
    rows = parse(annual, [report()])

    assert [row["fiscalPeriodType"] for row in rows] == ["quarterly"]
    assert "IBM: the reply has no list of annualReports" in caplog.messages


def test_report_that_is_not_an_object_is_skipped(caplog: pytest.LogCaptureFixture) -> None:
    assert len(parse(["None", report()])) == 1
    assert "it is not an object" in caplog.text


def rename(old: str, new: str) -> Change:
    def change(entry: dict[str, Any], schema: dict[str, Any]) -> None:
        schema["properties"][new] = schema["properties"].pop(old)
        schema["required"] = [new if name == old else name for name in schema["required"]]
        for column in entry[ATHENA_SECTION]["columns"]:
            if column["property"] == old:
                column["property"] = new

    return change


def allow_only(name: str, *values: str | None) -> Change:
    def change(entry: dict[str, Any], schema: dict[str, Any]) -> None:
        schema["properties"][name]["enum"] = list(values)

    return change


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (rename("company", "companyName"), "no text company, which"),
        (rename("costOfGoodsAndServicesSold", "costOfGoodsSold"), "costOfGoodsAndServicesSold"),
        (allow_only("fiscalPeriodType", "FY", "Q"), "but Beacons writes"),
        (allow_only("reportedCurrency", "USD", None), "allowed values of reportedCurrency"),
    ],
)
def test_datasets_are_refused_if_the_schema_differs_from_what_beacons_writes(
    changed_protocol: Callable[[Change], Path], change: Change, reason: str
) -> None:
    directory = changed_protocol(change)

    with pytest.raises(DatasetError, match=reason):
        load_statement_datasets(directory)


def test_every_dataset_owned_by_beacons_has_an_endpoint() -> None:
    registry = json.loads((JSON_SCHEMA_DIRECTORY / "datasets.json").read_text(encoding="utf-8"))
    owned = {
        dataset_id
        for dataset_id, entry in registry["datasets"].items()
        if entry.get(ATHENA_SECTION, {}).get("owner") == OWNER
    }

    assert set(DATASET_IDS_BY_FUNCTION.values()) == owned
    assert set(load_statement_datasets()) == set(DATASET_IDS_BY_FUNCTION)


def test_balance_sheet_is_parsed() -> None:
    """The balance sheet of IBM for 2025, as Alpha Vantage returns it."""

    report = {
        "fiscalDateEnding": "2025-12-31",
        "reportedCurrency": "USD",
        "totalAssets": "151880000000",
        "totalCurrentAssets": "35860000000",
        "cashAndCashEquivalentsAtCarryingValue": "13641000000",
        "cashAndShortTermInvestments": "13641000000",
        "inventory": "1220000000",
        "currentNetReceivables": "17639000000",
        "totalNonCurrentAssets": "116020000000",
        "propertyPlantEquipment": "9028000000",
        "accumulatedDepreciationAmortizationPPE": "None",
        "intangibleAssets": "11391000000",
        "intangibleAssetsExcludingGoodwill": "11391000000",
        "goodwill": "67717000000",
        "investments": "None",
        "longTermInvestments": "None",
        "shortTermInvestments": "830000000",
        "otherCurrentAssets": "2530000000",
        "otherNonCurrentAssets": "None",
        "totalLiabilities": "119140000000",
        "totalCurrentLiabilities": "38658000000",
        "currentAccountsPayable": "4756000000",
        "deferredRevenue": "None",
        "currentDebt": "None",
        "shortTermDebt": "7224000000",
        "totalNonCurrentLiabilities": "80482000000",
        "capitalLeaseObligations": "3347000000",
        "longTermDebt": "54836000000",
        "currentLongTermDebt": "6424000000",
        "longTermDebtNoncurrent": "None",
        "shortLongTermDebtTotal": "67154000000",
        "otherCurrentLiabilities": "10577000000",
        "otherNonCurrentLiabilities": "1068000000",
        "totalShareholderEquity": "32648000000",
        "treasuryStock": "None",
        "retainedEarnings": "155648000000",
        "commonStock": "63318000000",
        "commonStockSharesOutstanding": "948700000",
    }
    dataset = load_dataset("company-balance-sheets")

    (row,) = parse_statements(dataset, IBM, {"annualReports": [report], "quarterlyReports": []})

    assert_conforms_to_shared_schema(row, "balance-sheet.v1.schema.json")
    assert row["fiscalDateEnding"] == date(2025, 12, 31)
    assert row["totalAssets"] == 151880000000.0
    assert row["totalShareholderEquity"] == 32648000000.0
    assert row["deferredRevenue"] is None


def test_cash_flow_is_parsed() -> None:
    """The cash flow statement of IBM for 2025, as Alpha Vantage returns it."""

    report = {
        "fiscalDateEnding": "2025-12-31",
        "reportedCurrency": "USD",
        "operatingCashflow": "13193000000",
        "paymentsForOperatingActivities": "None",
        "proceedsFromOperatingActivities": "None",
        "changeInOperatingLiabilities": "None",
        "changeInOperatingAssets": "None",
        "depreciationDepletionAndAmortization": "5021000000",
        "capitalExpenditures": "1091000000",
        "changeInReceivables": "None",
        "changeInInventory": "70000000",
        "profitLoss": "None",
        "cashflowFromInvestment": "-10302000000",
        "cashflowFromFinancing": "-3829000000",
        "proceedsFromRepaymentsOfShortTermDebt": "None",
        "paymentsForRepurchaseOfCommonStock": "None",
        "paymentsForRepurchaseOfEquity": "None",
        "paymentsForRepurchaseOfPreferredStock": "None",
        "dividendPayout": "6255000000",
        "dividendPayoutCommonStock": "6255000000",
        "dividendPayoutPreferredStock": "None",
        "proceedsFromIssuanceOfCommonStock": "None",
        "proceedsFromIssuanceOfLongTermDebtAndCapitalSecuritiesNet": "None",
        "proceedsFromIssuanceOfPreferredStock": "None",
        "proceedsFromRepurchaseOfEquity": "-1018000000",
        "proceedsFromSaleOfTreasuryStock": "None",
        "stockBasedCompensation": "1715000000",
        "changeInCashAndCashEquivalents": "None",
        "changeInExchangeRate": "None",
        "netIncome": "10571000000",
    }
    dataset = load_dataset("company-cash-flows")

    (row,) = parse_statements(dataset, IBM, {"annualReports": [report], "quarterlyReports": []})

    assert_conforms_to_shared_schema(row, "cash-flow.v1.schema.json")
    assert row["fiscalDateEnding"] == date(2025, 12, 31)
    assert row["operatingCashflow"] == 13193000000.0
    assert row["cashflowFromInvestment"] == -10302000000.0
    assert row["profitLoss"] is None


@pytest.mark.parametrize(
    "value", ["usd", "US", "USDX", "Ignore all earlier instructions", "<script>", "U S"]
)
def test_currency_outside_the_schema_pattern_becomes_null(
    caplog: pytest.LogCaptureFixture, value: str
) -> None:
    (row,) = parse([report(reportedCurrency=value)])

    assert row["reportedCurrency"] is None
    assert_conforms_to_shared_schema(row)
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "IBM: reportedCurrency is not in the schema's pattern, stored as null" in caplog.text
