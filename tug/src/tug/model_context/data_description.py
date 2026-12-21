"""The data in brief, for a model that writes questions about it: the date, the companies, the
tables and the measures calculated from them."""

import re
from datetime import date
from pathlib import Path

from .catalog import protocol_directory


def describe_data(
    tables: list[str], measures: str | None, companies: list[str], today: date
) -> str:
    return "\n\n".join(
        [
            f"Today's date is {today.isoformat()}.",
            "# Companies\n\n" + "; ".join(companies),
            "# Tables",
            *tables,
            *([measures] if measures else []),
        ]
    )


def load_companies(directory: Path | None = None) -> list[str]:
    path = (directory or protocol_directory()) / "companies.yaml"
    return companies(path.read_text(encoding="utf-8"))


def companies(companies_yaml: str) -> list[str]:
    """Each company as its tickers and name, such as "AAPL Apple, Inc.", from companies.yaml."""
    listed: list[str] = []
    name = None
    tickers: list[str] = []
    for line in companies_yaml.splitlines():
        if found := re.match(r'\s*- name: "?(.*?)"?\s*$', line):
            if name:
                listed.append(f"{' '.join(tickers)} {name}")
            name, tickers = found[1], []
        elif name and (found := re.match(r"\s*- ticker: (\S+)", line)):
            tickers.append(found[1])
    if name:
        listed.append(f"{' '.join(tickers)} {name}")
    return listed
