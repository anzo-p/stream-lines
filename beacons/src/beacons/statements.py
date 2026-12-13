"""Turns Alpha Vantage financial statements into rows of a dataset."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from typing import Any

from beacons.companies import Company
from beacons.datasets import Column, Dataset

logger = logging.getLogger(__name__)

Value = str | float | date | None
Row = dict[str, Value]

REPORTS_BY_PERIOD_TYPE = {"annual": "annualReports", "quarterly": "quarterlyReports"}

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

            known = {
                "ticker": company.ticker,
                "company": company.name,
                "fiscalPeriodType": period_type,
            }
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
    period = _describe(known["fiscalPeriodType"], report)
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

    if column.arrow_type == "float64":
        if not NUMBER.fullmatch(text):
            raise _Unreadable("not a number")
        return float(text)

    if column.arrow_type == "date32":
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise _Unreadable("not a date") from None

    return text
