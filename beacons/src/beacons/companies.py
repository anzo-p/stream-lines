"""The companies to fetch, from the list shared in protocol/companies.yaml."""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from beacons.config import ConfigError

# A source checkout: stream-lines/beacons/src/beacons/companies.py
SHARED_COMPANIES_FILE = Path(__file__).resolve().parents[3] / "protocol" / "companies.yaml"


@dataclass(frozen=True)
class Company:
    """A company, identified by the ticker of its first listed security."""

    name: str
    ticker: str
    alphavantage_symbol: str


def load_companies(path: Path = SHARED_COMPANIES_FILE) -> tuple[Company, ...]:
    """Load the shared companies, each once even if it has several securities."""

    with path.open("r", encoding="utf-8") as companies_file:
        raw = yaml.safe_load(companies_file)

    raw_companies = raw.get("companies") if isinstance(raw, dict) else None
    if not isinstance(raw_companies, list) or not raw_companies:
        raise ConfigError(f"No companies in {path}.")
    return tuple(_parse_company(raw_company) for raw_company in raw_companies)


def select_companies(companies: Sequence[Company], tickers: Iterable[str]) -> tuple[Company, ...]:
    """Pick the companies with the given tickers."""

    by_ticker = {company.ticker: company for company in companies}
    wanted = [ticker.strip().upper() for ticker in tickers]
    unknown = [ticker for ticker in wanted if ticker not in by_ticker]
    if unknown:
        raise ConfigError(f"Not the first ticker of any shared company: {', '.join(unknown)}.")
    return tuple(by_ticker[ticker] for ticker in dict.fromkeys(wanted))


def pick_random_companies(companies: Sequence[Company], count: int) -> tuple[Company, ...]:
    """Pick up to count different companies at random."""

    return tuple(random.sample(companies, min(count, len(companies))))


def _parse_company(raw_company: Any) -> Company:
    try:
        security = raw_company["securities"][0]
        name = raw_company["name"]
        ticker = security["ticker"]
        symbol = security.get("alphavantage", {}).get("symbol", ticker)
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        raise ConfigError(f"Invalid company: {raw_company}.") from error

    if not all(isinstance(text, str) and text.strip() for text in (name, ticker, symbol)):
        raise ConfigError(f"Company name, ticker and symbol must be text: {raw_company}.")
    return Company(name=name, ticker=ticker, alphavantage_symbol=symbol)
