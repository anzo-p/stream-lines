import unittest
from datetime import date
from typing import Any

from fixtures import glue_table

from tug.model_context.catalog import load_catalog
from tug.model_context.publication import CatalogMismatch, published_partitions

CATALOG = load_catalog()
PRICES = CATALOG.dataset("securities-semi-hourly-prices")
INDEX = CATALOG.dataset("index-daily-change-regular-hours-cap-weight")


def served(**tables: dict[str, Any] | None) -> dict[str, dict[str, Any] | None]:
    glue: dict[str, dict[str, Any] | None] = {
        table.name: glue_table(table, date(2016, 1, 1), date(2026, 12, 1))
        for table in CATALOG.tables
    }
    glue.update(tables)
    return glue


class PublicationTests(unittest.TestCase):
    def mismatch(self, glue: dict[str, dict[str, Any] | None], message: str) -> None:
        with self.assertRaisesRegex(CatalogMismatch, message):
            published_partitions(CATALOG, glue)

    def test_reads_each_tables_published_partitions(self) -> None:
        published = published_partitions(CATALOG, served())
        self.assertEqual(
            (published[PRICES.name].first, published[PRICES.name].latest),
            (date(2016, 1, 1), date(2026, 12, 1)),
        )
        self.assertEqual(published[INDEX.name].latest, date(2026, 1, 1))
        self.assertEqual(str(published[INDEX.name].period), "P1Y")

    def test_stops_on_a_missing_table(self) -> None:
        self.mismatch(
            served(**{INDEX.name: None}),
            f"Glue has no table stream_lines_equity_research.{INDEX.name}. Publish it with floorist.",
        )

    def test_stops_on_missing_extra_or_retyped_columns(self) -> None:
        table = glue_table(PRICES)
        columns = table["StorageDescriptor"]["Columns"]
        columns.pop()
        columns.append({"Name": "volume", "Type": "bigint"})
        columns[0]["Type"] = "string"
        self.mismatch(
            served(**{PRICES.name: table}),
            "missing total_trading_value; extra volume; market_timestamp is string, not timestamp",
        )

    def test_stops_on_an_unpublished_table(self) -> None:
        table = glue_table(INDEX)
        table["PartitionKeys"] = []
        self.mismatch(served(**{INDEX.name: table}), "no published partitions")

    def test_stops_on_a_different_partition_period(self) -> None:
        table = glue_table(INDEX)
        table["Parameters"]["projection.partition_start.interval.unit"] = "MONTHS"
        self.mismatch(served(**{INDEX.name: table}), "does not project P1Y partitions")

    def test_stops_on_a_range_off_the_partition_starts(self) -> None:
        table = glue_table(INDEX)
        table["Parameters"]["projection.partition_start.range"] = "2016-01-01,2026-12-01"
        self.mismatch(served(**{INDEX.name: table}), "not P1Y partition starts")

    def test_names_every_table_glue_disagrees_on(self) -> None:
        with self.assertRaises(CatalogMismatch) as raised:
            published_partitions(CATALOG, served(**{PRICES.name: None, INDEX.name: None}))
        self.assertIn(PRICES.name, str(raised.exception))
        self.assertIn(INDEX.name, str(raised.exception))
