import copy
import json
import unittest
from collections.abc import Callable
from datetime import date
from typing import Any

from tug.model_context.catalog import (
    CatalogError,
    Derivation,
    catalog_from_protocol,
    load_catalog,
    protocol_directory,
)
from tug.model_context.partitions import PartitionPeriod, Partitions

PRICES = "securities-semi-hourly-prices"
SECURITIES_DAILY = "securities-daily-change-regular-hours"
INDEX_DAILY = "index-daily-change-regular-hours-cap-weight"
EQUAL_WEIGHT_INDEX_DAILY = "index-daily-change-regular-hours-equal-weight"
INCOME = "company-income-statements"
BALANCE = "company-balance-sheets"
CASH_FLOWS = "company-cash-flows"
STATEMENTS = (INCOME, BALANCE, CASH_FLOWS)
ECONOMIC = "economic-series-daily"


def protocol() -> tuple[dict[str, Any], dict[str, Any]]:
    directory = protocol_directory() / "datasets"
    registry = json.loads((directory / "datasets.json").read_text())
    schemas = {path.name: json.loads(path.read_text()) for path in directory.glob("*.schema.json")}
    return registry, schemas


class CatalogTests(unittest.TestCase):
    def test_reads_every_athena_table_from_the_protocol(self) -> None:
        catalog = load_catalog()
        self.assertEqual(
            (catalog.catalog, catalog.database), ("AwsDataCatalog", "stream_lines_equity_research")
        )
        self.assertEqual(
            {
                table.dataset_id: (table.name, str(table.partition_period))
                for table in catalog.tables
            },
            {
                PRICES: ("securities_semi_hourly_prices", "P1M"),
                SECURITIES_DAILY: ("securities_daily_change_regular_hours", "P1Y"),
                INDEX_DAILY: ("index_daily_change_regular_hours_cap_weight", "P1Y"),
                EQUAL_WEIGHT_INDEX_DAILY: ("index_daily_change_regular_hours_equal_weight", "P1Y"),
                INCOME: ("company_income_statements", "P1Y"),
                BALANCE: ("company_balance_sheets", "P1Y"),
                CASH_FLOWS: ("company_cash_flows", "P1Y"),
                ECONOMIC: ("economic_series_daily", "P1Y"),
            },
        )
        for table in catalog.tables:
            self.assertEqual(table.partition_key, "partition_start")
            self.assertTrue(all(column.description for column in table.columns))
            self.assertTrue(table.coverage_semantics)
            if table.dataset_id in STATEMENTS:
                self.assertEqual(table.owner, "beacons")
                self.assertEqual(table.partition_date_column, "fiscal_date_ending")
                self.assertEqual(table.key, ("ticker", "fiscal_period_type", "fiscal_date_ending"))
                self.assertIsNone(table.session_semantics)
            elif table.dataset_id == ECONOMIC:
                self.assertEqual(table.owner, "floorist")
                self.assertEqual(table.partition_date_column, "market_timestamp")
                self.assertEqual(table.key, ("market_timestamp", "series_id"))
                self.assertTrue(table.timestamp_semantics)
                self.assertIsNone(table.session_semantics)
            else:
                self.assertEqual(table.owner, "floorist")
                self.assertEqual(table.partition_date_column, "market_timestamp")
                self.assertEqual(table.key, ("market_timestamp", "ticker"))
                self.assertTrue(table.timestamp_semantics and table.session_semantics)

        self.assertEqual(
            {table.dataset_id for table in catalog.tables if table.session_in_progress_semantics},
            {PRICES, SECURITIES_DAILY, INDEX_DAILY, EQUAL_WEIGHT_INDEX_DAILY},
        )

        prices = catalog.dataset(PRICES)
        self.assertEqual(len(prices.columns), 10)
        self.assertEqual(prices.derived_from, ())
        self.assertEqual(
            catalog.dataset(SECURITIES_DAILY).derived_from[0].on, (("ticker", "ticker"),)
        )
        self.assertEqual(
            catalog.dataset(SECURITIES_DAILY).derived_from[0].on_new_york_date,
            (("market_timestamp", "market_timestamp"),),
        )
        derivation = catalog.dataset(INDEX_DAILY).derived_from[0]
        self.assertIsInstance(derivation, Derivation)
        self.assertEqual(derivation.source, "securities_daily_change_regular_hours")
        self.assertEqual(derivation.on, (("market_timestamp", "market_timestamp"),))
        self.assertEqual(derivation.on_new_york_date, ())

    def rejects(
        self, change: Callable[[dict[str, Any], dict[str, Any]], None], message: str
    ) -> None:
        registry, schemas = copy.deepcopy(protocol())
        change(registry, schemas)
        with self.assertRaisesRegex(CatalogError, message):
            catalog_from_protocol(registry, schemas.__getitem__)

    def test_reads_the_values_a_column_allows_from_the_schema(self) -> None:
        catalog = load_catalog()
        series_id = next(
            column for column in catalog.dataset(ECONOMIC).columns if column.name == "series_id"
        )
        self.assertIn("VIXCLS", series_id.allowed_values)
        self.assertIn("VXVCLS", series_id.allowed_values)
        fiscal_period_type = next(
            column
            for column in catalog.dataset(INCOME).columns
            if column.name == "fiscal_period_type"
        )
        self.assertEqual(fiscal_period_type.allowed_values, ("annual", "quarterly"))
        ticker = next(
            column for column in catalog.dataset(PRICES).columns if column.name == "ticker"
        )
        self.assertEqual(ticker.allowed_values, ())

    def test_rejects_allowed_values_that_are_not_a_list_of_text(self) -> None:
        for enum in ("VIXCLS", ["VIXCLS", 7], ["VIXCLS", " "]):

            def change(_: dict[str, Any], schemas: dict[str, Any], enum: object = enum) -> None:
                schemas["economic-series.v1.schema.json"]["properties"]["seriesId"]["enum"] = enum

            with self.subTest(enum=enum):
                self.rejects(change, "seriesId enum")

    def test_rejects_an_unsupported_partition_period(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][PRICES]["athena"]["partitionPeriod"] = "P1W"

        self.rejects(change, "partitionPeriod")

    def test_rejects_a_required_property_without_a_column(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][PRICES]["athena"]["columns"].pop()

        self.rejects(change, "required properties")

    def test_rejects_a_column_for_an_unknown_property(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][PRICES]["athena"]["columns"][1]["property"] = "symbol"

        self.rejects(change, "symbol")

    def test_rejects_a_property_without_a_description(self) -> None:
        def change(_: dict[str, Any], schemas: dict[str, Any]) -> None:
            del schemas["price-change.v1.schema.json"]["properties"]["ticker"]["description"]

        self.rejects(change, "ticker description")

    def test_rejects_a_table_without_an_owner(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"]["securities-semi-hourly-prices"]["athena"]["owner"]

        self.rejects(change, "athena.owner")

    def test_rejects_missing_semantics(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"][INDEX_DAILY]["coverageSemantics"]

        self.rejects(change, "coverageSemantics")

    def test_rejects_a_key_without_a_column(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][INDEX_DAILY]["key"] = ["marketTimestamp", "isin"]

        self.rejects(change, "key isin")

    def test_rejects_a_derivation_from_an_unknown_dataset(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            derived = registry["datasets"][INDEX_DAILY]["derivedFrom"]
            derived["securities-daily-change"] = derived.pop(SECURITIES_DAILY)

        self.rejects(change, "unknown dataset")

    def test_rejects_tables_in_two_databases(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][INDEX_DAILY]["athena"]["database"] = "elsewhere"

        self.rejects(change, "one Glue database")

    def test_rejects_a_partition_date_column_that_holds_no_date(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][PRICES]["athena"]["columns"][0]["glueType"] = "string"

        self.rejects(change, "glueType timestamp or date")

    def test_rejects_a_partition_key_without_its_property(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"][INCOME]["athena"]["partitionKeys"][0]["property"]

        self.rejects(change, "partition key property None has no Athena column")

    def test_timestamps_need_their_semantics(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"][PRICES]["timestampSemantics"]

        self.rejects(change, "timestampSemantics")

    def test_a_session_in_progress_needs_its_semantics(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"][INDEX_DAILY]["sessionInProgressSemantics"]

        self.rejects(change, "sessionInProgressSemantics must be a nonempty string")

    def test_session_in_progress_semantics_need_the_flag(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            del registry["datasets"][INDEX_DAILY]["athena"]["includesSessionInProgress"]

        self.rejects(change, "includesSessionInProgress is not true")

    def test_rejects_a_session_in_progress_flag_that_is_not_true_or_false(self) -> None:
        def change(registry: dict[str, Any], _: dict[str, Any]) -> None:
            registry["datasets"][INDEX_DAILY]["athena"]["includesSessionInProgress"] = 1

        self.rejects(change, "must be true or false")


class PartitionPeriodTests(unittest.TestCase):
    def test_reads_and_writes_iso_durations(self) -> None:
        for value in ("P1M", "P1Y", "P7D"):
            self.assertEqual(str(PartitionPeriod.parse(value)), value)
        for value in ("P0D", "P2M", "P1W", "month", "7d"):
            with self.assertRaises(ValueError):
                PartitionPeriod.parse(value)

    def test_partition_starts(self) -> None:
        day = date(2026, 11, 11)
        self.assertEqual(
            Partitions(PartitionPeriod.parse("P1M"), date(2016, 1, 1), day).start_of(day),
            date(2026, 11, 1),
        )
        self.assertEqual(
            Partitions(PartitionPeriod.parse("P1Y"), date(2016, 1, 1), day).start_of(day),
            date(2026, 1, 1),
        )
        self.assertEqual(
            Partitions(PartitionPeriod.parse("P7D"), date(2026, 11, 3), day).start_of(day),
            date(2026, 11, 10),
        )
        # Days before the first partition match no partition key.
        self.assertEqual(
            Partitions(PartitionPeriod.parse("P1Y"), date(2016, 1, 1), day).start_of(
                date(2015, 5, 5)
            ),
            date(2015, 5, 5),
        )
