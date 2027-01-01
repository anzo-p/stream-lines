import json
import unittest
from typing import Any

from tug.model_context.catalog import (
    CatalogError,
    load_catalog,
    market_indicators_from_protocol,
    protocol_directory,
)


def protocol_indicators() -> dict[str, Any]:
    path = protocol_directory() / "datasets" / "market-indicators.json"
    return json.loads(path.read_text(encoding="utf-8"))


class MarketIndicatorsTests(unittest.TestCase):
    def test_reads_every_note_of_the_protocol(self) -> None:
        catalog = load_catalog()
        assert catalog.market_indicators is not None
        notes = {note.name: note for note in catalog.market_indicators.indicators}
        self.assertEqual(list(notes), list(protocol_indicators()["indicators"]))
        self.assertEqual(notes["vix_term_structure"].series, ("VIXCLS", "VXVCLS"))
        for note in notes.values():
            with self.subTest(note.name):
                self.assertTrue(note.calculation and note.reading and note.limits)

    def rejects(self, change: dict[str, Any], problem: str) -> None:
        content = protocol_indicators()
        content["indicators"]["vix_term_structure"].update(change)
        with self.assertRaisesRegex(CatalogError, problem):
            market_indicators_from_protocol(content, load_catalog())

    def test_refuses_a_note_that_names_what_the_tables_do_not_have(self) -> None:
        self.rejects(
            {"calculation": "VIXCLS divided by VXVCLS, from economic_series_weekly."},
            "vix_term_structure names economic_series_weekly, which are neither tables",
        )

    def test_refuses_a_series_that_no_column_holds(self) -> None:
        self.rejects(
            {
                "calculation": "VIXCLS divided by VXVCLS or VIX9D on the same market_timestamp.",
                "series": ["VIXCLS", "VXVCLS", "VIX9D"],
            },
            "vix_term_structure lists VIX9D, which no column holds",
        )

    def test_refuses_a_listed_series_that_the_note_does_not_name(self) -> None:
        self.rejects(
            {"series": ["VIXCLS", "VXVCLS", "DGS3MO"]},
            "vix_term_structure lists DGS3MO without naming it",
        )

    def test_refuses_a_note_without_its_parts(self) -> None:
        for part in ("calculation", "reading", "limits"):
            content = protocol_indicators()
            del content["indicators"]["breadth"][part]
            with self.subTest(part), self.assertRaisesRegex(CatalogError, part):
                market_indicators_from_protocol(content, load_catalog())

    def test_refuses_other_names_than_a_list(self) -> None:
        self.rejects({"alsoCalled": "VIX ratio"}, "vix_term_structure alsoCalled must be a list")
