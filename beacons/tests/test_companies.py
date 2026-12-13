from pathlib import Path

import pytest

from beacons.companies import (
    Company,
    load_companies,
    pick_random_companies,
    select_companies,
)
from beacons.config import ConfigError


def load(tmp_path: Path, text: str) -> tuple[Company, ...]:
    path = tmp_path / "companies.yaml"
    path.write_text(text, encoding="utf-8")
    return load_companies(path)


def test_shared_companies_have_unique_names_and_tickers() -> None:
    companies = load_companies()

    assert companies
    assert len({company.name for company in companies}) == len(companies)
    assert len({company.ticker for company in companies}) == len(companies)


def test_company_with_several_securities_is_loaded_once_by_its_first() -> None:
    alphabet = [company for company in load_companies() if company.name == "Alphabet, Inc."]

    assert [company.ticker for company in alphabet] == ["GOOGL"]


def test_symbol_is_the_ticker_unless_overridden() -> None:
    symbols = {company.ticker: company.alphavantage_symbol for company in load_companies()}

    assert symbols["IBM"] == "IBM"
    assert symbols["BRK.B"] == "BRK-B"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "companies: []",
        "companies:\n  - name: No Securities",
        "companies:\n  - name: Empty\n    securities: []",
        "companies:\n  - name: ON Semiconductor\n    securities:\n      - ticker: ON",
    ],
)
def test_invalid_companies_are_rejected(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load(tmp_path, text)


def test_select_companies_ignores_case_and_repeats() -> None:
    selected = select_companies(load_companies(), ["msft", "IBM", "MSFT"])

    assert [company.ticker for company in selected] == ["MSFT", "IBM"]


def test_select_companies_rejects_unknown_tickers() -> None:
    with pytest.raises(ConfigError, match="NOPE"):
        select_companies(load_companies(), ["IBM", "NOPE"])


def test_pick_random_companies_picks_different_ones() -> None:
    companies = load_companies()

    picked = pick_random_companies(companies, 6)

    assert len(set(picked)) == 6
    assert set(picked) <= set(companies)


def test_pick_random_companies_picks_at_most_all() -> None:
    companies = load_companies()

    assert set(pick_random_companies(companies, len(companies) + 1)) == set(companies)
