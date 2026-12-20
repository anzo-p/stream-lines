"""The pool of starters: each section has a simple and a deep list, each with the number wanted.
The newest starters are last in their list, so renewing drops from the start."""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from tug.model_context.catalog import protocol_directory

STARTERS_FILE = protocol_directory() / "conversations" / "starters.json"
LEVELS = ("simple", "deep")
MAX_CHARS = 120
_YEAR = re.compile(r"\b(?:19|20)[0-9]{2}\b")
_MONTH = re.compile(
    r"\b(?:January|February|March|April|June|July|August|September|October|November|December)\b"
)

Pool = dict[str, Any]
Shelf = dict[str, Any]
# section, level, how many, the pool: new candidates
Write = Callable[[Pool, str, str, int], list[str]]
# candidates: the level each one measured as, or None when it failed or went past the limits
Check = Callable[[list[str]], dict[str, str | None]]


def load(path: Path = STARTERS_FILE) -> Pool:
    pool: Pool = json.loads(path.read_text(encoding="utf-8"))
    for section, level, shelf in shelves(pool):
        if not isinstance(shelf.get("wanted"), int) or shelf["wanted"] < 0:
            raise ValueError(f"{section}.{level}.wanted must be a whole number, 0 or more.")
        if not all(isinstance(text, str) for text in shelf.get("starters", [])):
            raise ValueError(f"{section}.{level}.starters must be a list of texts.")
        shelf.setdefault("starters", [])
    return pool


def save(pool: Pool, path: Path = STARTERS_FILE) -> None:
    path.write_text(json.dumps(pool, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def shelves(pool: Pool) -> Iterator[tuple[str, str, Shelf]]:
    for section, content in pool["sections"].items():
        for level in LEVELS:
            yield section, level, content[level]


def key(text: str) -> str:
    """The same for texts that differ only in case, spacing or punctuation."""
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def problem(text: str, taken: set[str]) -> str | None:
    """Why the text cannot be a starter, or None when it can."""
    if not text.endswith("?"):
        return "not a question"
    if len(text) > MAX_CHARS:
        return f"longer than {MAX_CHARS} characters"
    if _YEAR.search(text) or _MONTH.search(text):
        return "a fixed date"
    if key(text) in taken:
        return "a repeat"
    return None


def renew(pool: Pool, percent: int) -> int:
    """Drops the oldest percent of each list, at least one from each that has any."""
    dropped = 0
    for _, _, shelf in shelves(pool):
        count = min(len(shelf["starters"]), max(1, round(len(shelf["starters"]) * percent / 100)))
        del shelf["starters"][:count]
        dropped += count
    return dropped


def fill(
    pool: Pool,
    write: Write,
    check: Check | None = None,
    *,
    rounds: int = 3,
    report: Callable[[str], None] = print,
) -> int:
    """Tops each list up to its wanted number. Returns how many starters it added."""
    added = 0
    for section, level, shelf in shelves(pool):
        for _ in range(rounds):
            missing = shelf["wanted"] - len(shelf["starters"])
            if missing <= 0:
                break
            report(f"{section} {level}: writing {missing}")
            fitting = _fitting(write(pool, section, level, missing), _taken(pool), report)
            if check and fitting:
                fitting = _measured_as(level, check(fitting), report)
            shelf["starters"].extend(fitting[:missing])
            added += len(fitting[:missing])
    return added


def measured_level(summary: Mapping[str, Any], max_sql: int, max_turns: int) -> str | None:
    """The level Tug's work on an answer shows: simple with at most two queries, deep with at most
    half of each limit. None when Tug did not answer or reached a limit."""
    if summary.get("outcome") != "answered" or summary.get("limits_reached"):
        return None
    sql, turns = summary["sql_query_attempts"], summary["bedrock_calls"]
    if sql <= 2:
        return "simple"
    if sql <= max_sql // 2 and turns <= max_turns // 2:
        return "deep"
    return None


def _taken(pool: Pool) -> set[str]:
    return {key(text) for _, _, shelf in shelves(pool) for text in shelf["starters"]}


def _fitting(candidates: list[str], taken: set[str], report: Callable[[str], None]) -> list[str]:
    fitting = []
    for candidate in candidates:
        text = " ".join(candidate.split())
        if reason := problem(text, taken):
            report(f"  left out, {reason}: {text}")
            continue
        taken.add(key(text))
        fitting.append(text)
    return fitting


def _measured_as(
    level: str, measured: Mapping[str, str | None], report: Callable[[str], None]
) -> list[str]:
    kept = []
    for text, actual in measured.items():
        if actual == level:
            kept.append(text)
        else:
            report(f"  left out, Tug found it {actual or 'too hard'}: {text}")
    return kept
