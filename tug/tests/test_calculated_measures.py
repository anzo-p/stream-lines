import json
import unittest
from dataclasses import replace

from tug.model_context.catalog import (
    CatalogError,
    load_catalog,
    measures_from_protocol,
    protocol_directory,
)
from tug.model_context.context import describe_measures

INCOME = "company-income-statements"


def protocol_measures() -> dict:
    path = protocol_directory() / "datasets" / "calculated-measures.json"
    return json.loads(path.read_text(encoding="utf-8"))


class CalculatedMeasuresTests(unittest.TestCase):
    def test_calculates_every_measure_of_the_protocol_from_columns_and_measures(self) -> None:
        catalog = load_catalog()
        assert catalog.calculated_measures is not None
        names = [measure.name for measure in catalog.calculated_measures.measures]
        self.assertEqual(names, list(protocol_measures()["measures"]))
        described = describe_measures(catalog, "human")
        assert described is not None
        for name in names:
            self.assertIn(f"\n- {name}", described)
        self.assertIn(
            "- price_to_earnings (P/E, price-earnings ratio) = closing_price / earnings_per_share",
            described,
        )

    def test_refuses_a_measure_that_neither_columns_nor_measures_calculate(self) -> None:
        catalog = load_catalog()
        for formula, problem in (
            ("closing_price / earnings_per_shares", "earnings_per_shares"),
            ("price_to_earnings * 2", "uses itself"),
        ):
            content = protocol_measures()
            content["measures"]["price_to_earnings"]["formula"] = formula
            with self.subTest(formula=formula), self.assertRaisesRegex(CatalogError, problem):
                measures_from_protocol(content, catalog)

    def test_refuses_a_measure_without_a_formula(self) -> None:
        content = protocol_measures()
        del content["measures"]["price_to_earnings"]["formula"]
        with self.assertRaisesRegex(CatalogError, "formula"):
            measures_from_protocol(content, load_catalog())

    def test_shows_only_the_measures_that_the_tables_at_hand_calculate(self) -> None:
        catalog = load_catalog()
        only_income = replace(catalog, tables=(catalog.dataset(INCOME),))
        described = describe_measures(only_income, "human")
        assert described is not None
        self.assertIn("- net_margin (profit margin) = net_income / total_revenue", described)
        for needs_other_tables in ("market_value", "price_to_earnings", "return_on_equity"):
            self.assertNotIn(f"- {needs_other_tables}", described)
        self.assertIsNone(describe_measures(replace(catalog, calculated_measures=None), "human"))

    def test_describes_the_measures_in_the_style_asked_for(self) -> None:
        content = protocol_measures()
        content["formal"] = {"description": "FORMAL INTRODUCTION"}
        content["measures"]["price_to_book"]["formal"] = {"description": "FORMAL P/B"}
        catalog = load_catalog()
        catalog = replace(catalog, calculated_measures=measures_from_protocol(content, catalog))

        formal = describe_measures(catalog, "formal")
        human = describe_measures(catalog, "human")

        assert formal is not None and human is not None
        self.assertIn("FORMAL INTRODUCTION", formal)
        self.assertIn("= market_value / book_value. FORMAL P/B\n", formal)
        self.assertIn(content["description"], human)
        self.assertNotIn("FORMAL", human)

    def test_refuses_a_formal_text_without_its_human_one(self) -> None:
        content = protocol_measures()
        content["measures"]["current_ratio"].pop("description", None)
        content["measures"]["current_ratio"]["formal"] = {"description": "assets/liabilities"}
        with self.assertRaisesRegex(CatalogError, "current_ratio formal.description has no"):
            measures_from_protocol(content, load_catalog())


if __name__ == "__main__":
    unittest.main()
