"""Turns Alpha Vantage financial statements into rows of a dataset."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from beacons.alphavantage import REPORTS_BY_PERIOD_TYPE, AlphaVantageFunction
from beacons.companies import Company
from beacons.datasets import (
    JSON_SCHEMA_DIRECTORY,
    ArrowType,
    Column,
    Dataset,
    DatasetError,
    load_dataset,
)

logger = logging.getLogger(__name__)

Value = str | float | date | None
Row = dict[str, Value]

DATASET_IDS_BY_FUNCTION = {
    AlphaVantageFunction.INCOME_STATEMENT: "company-income-statements",
    AlphaVantageFunction.BALANCE_SHEET: "company-balance-sheets",
    AlphaVantageFunction.CASH_FLOW: "company-cash-flows",
}

PERIOD_TYPE = "fiscalPeriodType"

# The properties that are not in the reports, so Beacons fills them in itself.
OWN_PROPERTIES = ("ticker", "company", PERIOD_TYPE)

# Fields that Alpha Vantage spells differently from the schema.
ALPHAVANTAGE_FIELDS = {"costOfGoodsAndServicesSold": "costofGoodsAndServicesSold"}

NUMBER = re.compile(r"-?\d+(\.\d+)?")
MAX_LOGGED_EXAMPLES = 3


class _Unreadable(ValueError):
    """Raised when a value does not have the type of its column."""


class _Problems:
    """Collects what could not be parsed, to log each kind of problem once per company."""

    def __init__(self) -> None:
        self._examples: defaultdict[tuple[int, str], list[str]] = defaultdict(list)

    def add(self, level: int, problem: str, example: str) -> None:
        self._examples[level, problem].append(example)

    def log(self, ticker: str) -> None:
        for (level, problem), examples in self._examples.items():
            shown = ", ".join(examples[:MAX_LOGGED_EXAMPLES])
            logger.log(
                level, "%s: %s. Reports: %d, such as %s", ticker, problem, len(examples), shown
            )


def load_statement_datasets(
    directory: Path = JSON_SCHEMA_DIRECTORY,
) -> dict[AlphaVantageFunction, Dataset]:
    """Load the dataset of each endpoint.

    Rows take their fields and types from the schema. What Beacons itself knows about them is
    checked here, so that it does not start if the schema says otherwise.
    """

    datasets = {
        function: load_dataset(dataset_id, directory)
        for function, dataset_id in DATASET_IDS_BY_FUNCTION.items()
    }
    for dataset in datasets.values():
        _check_own_properties(dataset)

    properties = {column.property for dataset in datasets.values() for column in dataset.columns}
    if unknown := ALPHAVANTAGE_FIELDS.keys() - properties:
        raise DatasetError(f"No schema has {', '.join(sorted(unknown))}, which Beacons writes.")
    return datasets


def _check_own_properties(dataset: Dataset) -> None:
    text_properties = {c.property for c in dataset.columns if c.arrow_type is ArrowType.TEXT}
    if missing := set(OWN_PROPERTIES) - text_properties:
        raise DatasetError(
            f"{dataset.id} has no text {', '.join(sorted(missing))}, which Beacons writes."
        )

    for column in dataset.columns:
        if column.allowed_values is None:
            continue
        if column.property != PERIOD_TYPE:
            raise DatasetError(f"Beacons does not check the allowed values of {column.property}.")
        if not REPORTS_BY_PERIOD_TYPE.keys() <= set(column.allowed_values):
            raise DatasetError(
                f"{dataset.id} allows {list(column.allowed_values)} as {PERIOD_TYPE}, "
                f"but Beacons writes {list(REPORTS_BY_PERIOD_TYPE)}."
            )


def parse_statements(dataset: Dataset, company: Company, payload: Mapping[str, Any]) -> list[Row]:
    """Parse the annual and quarterly reports of a company.

    A value that is missing or unreadable becomes null. If the column can not be null, the whole
    report is skipped.
    """

    rows: dict[tuple[Value, ...], Row] = {}
    problems = _Problems()

    for period_type, reports_field in REPORTS_BY_PERIOD_TYPE.items():
        reports = payload.get(reports_field)
        if not isinstance(reports, list):
            logger.error("%s: the reply has no list of %s", company.ticker, reports_field)
            continue

        for report in reports:
            if not isinstance(report, dict):
                problems.add(logging.ERROR, "report skipped, it is not an object", period_type)
                continue

            known = dict(
                zip(OWN_PROPERTIES, (company.ticker, company.name, period_type), strict=True)
            )
            row = _parse_report(dataset, known, report, problems)
            if row is None:
                continue

            key = tuple(row[property_name] for property_name in dataset.key)
            if key in rows:
                example = _describe(period_type, report)
                problems.add(logging.ERROR, "report skipped, its period is repeated", example)
                continue
            rows[key] = row

    problems.log(company.ticker)
    return list(rows.values())


def _parse_report(
    dataset: Dataset,
    known: Mapping[str, str],
    report: Mapping[str, Any],
    problems: _Problems,
) -> Row | None:
    period = _describe(known[PERIOD_TYPE], report)
    row: Row = dict(known)
    is_complete = True
    unknown_fields = set(report)

    for column in dataset.columns:
        if column.property in known:
            continue

        field = ALPHAVANTAGE_FIELDS.get(column.property, column.property)
        unknown_fields.discard(field)
        value: Value = None
        problem = None
        example = period
        if field not in report:
            problem = f"{field} is not in the report"
        else:
            try:
                value = _parse_value(column, report[field])
            except _Unreadable as error:
                problem = f"{field} is {error}"
                example = f"{period} ({str(report[field])[:40]!r})"

        if value is None and not column.nullable:
            is_complete = False
            problems.add(
                logging.ERROR, f"report skipped, {problem or f'{field} has no value'}", example
            )
        elif problem:
            problems.add(logging.WARNING, f"{problem}, stored as null", example)
        row[column.property] = value

    for field in sorted(unknown_fields):
        problems.add(logging.WARNING, f"{field} is ignored, the schema does not have it", period)

    return row if is_complete else None


def _describe(period_type: str, report: Mapping[str, Any]) -> str:
    return f"{period_type} {str(report.get('fiscalDateEnding'))[:40]}"


def _parse_value(column: Column, raw: Any) -> Value:
    text = "" if raw is None else str(raw).strip()
    if text in ("", "None"):
        return None

    match column.arrow_type:
        case ArrowType.TEXT:
            if column.text_pattern and not column.text_pattern.search(text):
                raise _Unreadable("not in the schema's pattern")
            return text
        case ArrowType.NUMBER:
            if not NUMBER.fullmatch(text):
                raise _Unreadable("not a number")
            return float(text)
        case ArrowType.DATE:
            try:
                return date.fromisoformat(text)
            except ValueError:
                raise _Unreadable("not a date") from None
