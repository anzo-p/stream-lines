"""Asks a Bedrock model for new starters, describing the data as Tug sees it."""

import json
import re
from datetime import date
from typing import Any

from tug.aws.bedrock import BedrockModel

from .pool import MAX_CHARS, Pool

_RULES = f"""You write conversation starters for an equity research agent that answers questions about US \
stocks, by querying the tables below with SQL. A starter is a question a curious investor \
might ask, which the tables can answer.

Rules:
- One question, at most {MAX_CHARS} characters, ending with a question mark.
- Use relative times, such as this week, last month, the last year or the latest fiscal year. \
Never name a year, a month or a date.
- Ask only about the companies below and only about what the tables hold.
- Make each starter differ from the others in its subject and companies.
- Answer with a JSON array of strings, and nothing else."""


class StarterWriter:
    def __init__(self, client: Any, model: BedrockModel, data: str) -> None:
        self._client = client
        self._model = model
        self._system: list[dict[str, Any]] = [{"text": f"{_RULES}\n\n{data}"}]
        if model.cache_prompt:
            self._system.append({"cachePoint": {"type": "default"}})

    def __call__(self, pool: Pool, section: str, level: str, count: int) -> list[str]:
        response = self._client.converse(
            modelId=self._model.model_id,
            system=self._system,
            messages=[
                {"role": "user", "content": [{"text": request(pool, section, level, count)}]}
            ],
            inferenceConfig={"maxTokens": self._model.max_tokens},
        )
        content = response["output"]["message"]["content"]
        return parse_starters("".join(block.get("text", "") for block in content))


def describe_data(tables: list[str], companies: list[str], today: date) -> str:
    return "\n\n".join(
        [
            f"Today's date is {today.isoformat()}.",
            "# Companies\n\n" + "; ".join(companies),
            "# Tables",
            *tables,
        ]
    )


def request(pool: Pool, section: str, level: str, count: int) -> str:
    existing = [
        text
        for content in pool["sections"].values()
        for name in ("simple", "deep")
        for text in content[name]["starters"]
    ]
    lines = [
        f"Write {count} new starters.",
        f"Subject: {pool['sections'][section]['about']}",
        f"Work for the agent: {pool['levels'][level]}",
    ]
    if existing:
        lines += ["", "Do not repeat these, which we have already:", *(f"- {t}" for t in existing)]
    return "\n".join(lines)


def parse_starters(text: str) -> list[str]:
    """The strings of the JSON array in the reply, or none when it has no such array."""
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        return []
    try:
        parsed = json.loads(text[start : end + 1])
    except ValueError:
        return []
    return [item for item in parsed if isinstance(item, str)] if isinstance(parsed, list) else []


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
