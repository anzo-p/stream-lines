"""The system prompt: the tables as protocol/datasets describes them, the rules and examples."""

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from . import instructions
from .catalog import NAME_IN_TEXT, Catalog, Derivation, Measure, Table
from .guidance import Guidance
from .partitions import Partitions
from .recipes import example_queries
from .tools import RUN_PYTHON_TOOL

PERIODS = {"MONTHS": "calendar month", "YEARS": "calendar year"}


def equity_research_context(
    catalog: Catalog,
    published: Mapping[str, Partitions],
    *,
    tools: Sequence[dict[str, Any]],
    max_rows: int,
    max_chars: int,
    max_query_attempts: int,
    max_python_sessions: int | None = None,
    today: date | None = None,
    guidance: Guidance = Guidance.GUIDED,
) -> str:
    today = today or datetime.now(timezone.utc).date()
    sections = [f"{instructions.TOOL_SELECTION} {instructions.INDICATOR_CHOICE[guidance]}"]
    if any(tool["name"] == RUN_PYTHON_TOOL for tool in tools):
        sections.append(instructions.python_analysis(max_python_sessions))
    sections.append("# Tables")
    sections.extend(describe_tables(catalog, published))
    if measures := describe_measures(catalog, guidance):
        sections.append(measures)
    if guidance is Guidance.GUIDED and (indicators := describe_market_indicators(catalog)):
        sections.append(indicators)
    sections.append(f"# Writing SQL\n\nToday's UTC date is {today.isoformat()}.")
    date_columns = sorted({table.partition_date_column for table in catalog.tables})
    sections.append(
        instructions.SQL_RULES.format(
            max_rows=max_rows,
            max_chars=max_chars,
            max_query_attempts=max_query_attempts,
            date_columns=" or ".join(date_columns),
        )
    )
    examples = [
        f"{question}:\n```sql\n{sql}\n```"
        for question, sql in example_queries(catalog, today, guidance)
    ]
    if examples:
        sections.extend([f"# Example queries\n\n{instructions.EXAMPLES}", *examples])
    sections.append(f"# Answering\n\n{instructions.ANSWER}")
    return "\n\n".join(sections)


def describe_measures(catalog: Catalog, guidance: Guidance = Guidance.GUIDED) -> str | None:
    """The calculated measures that the catalog's columns can calculate, only the building blocks
    among them in exploratory mode, or None without any."""
    if catalog.calculated_measures is None:
        return None
    calculable = _calculable_measures(catalog)
    if guidance is Guidance.EXPLORATORY:
        calculable = [measure for measure in calculable if measure.building_block]
    if not calculable:
        return None
    lines = []
    for measure in calculable:
        line = f"- {measure.name}"
        if measure.also_called:
            line += f" ({', '.join(measure.also_called)})"
        line += f" = {measure.formula}"
        if measure.description:
            line += f". {measure.description}"
        lines.append(line)
    return "\n\n".join(
        ["# Calculated measures", catalog.calculated_measures.description, "\n".join(lines)]
    )


def _calculable_measures(catalog: Catalog) -> list[Measure]:
    """The measures that the catalog's columns can calculate, in the protocol's order."""
    if catalog.calculated_measures is None:
        return []
    available = {column.name for table in catalog.tables for column in table.columns}
    calculable: list[Measure] = []
    remaining = list(catalog.calculated_measures.measures)
    while found := [measure for measure in remaining if measure.parts <= available]:
        calculable.extend(found)
        available |= {measure.name for measure in found}
        remaining = [measure for measure in remaining if measure not in found]
    return [measure for measure in catalog.calculated_measures.measures if measure in calculable]


def describe_market_indicators(catalog: Catalog) -> str | None:
    """The notes on market indicators whose tables, columns and measures are all in the catalog,
    or None without any."""
    if catalog.market_indicators is None:
        return None
    available = {table.name for table in catalog.tables}
    available |= {column.name for table in catalog.tables for column in table.columns}
    available |= {measure.name for measure in _calculable_measures(catalog)}
    notes = []
    for indicator in catalog.market_indicators.indicators:
        if not set(NAME_IN_TEXT.findall(indicator.text)) <= available:
            continue
        name = indicator.name
        if indicator.also_called:
            name += f" ({', '.join(indicator.also_called)})"
        notes.append(
            f"- {name}\n  Calculation: {indicator.calculation}\n  Reading: {indicator.reading}"
            f"\n  Limits: {indicator.limits}"
        )
    if not notes:
        return None
    return "\n\n".join(
        ["# Market indicators", catalog.market_indicators.description, "\n".join(notes)]
    )


def describe_tables(catalog: Catalog, published: Mapping[str, Partitions]) -> list[str]:
    """The tables in brief, then each as the model reads it: its meaning, columns and the dates
    it covers."""
    overview = "\n".join(
        _with_column_names(
            f"- {catalog.database}.{table.name}: {_first_sentence(table.grain)}", catalog, table
        )
        for table in catalog.tables
    )
    return [
        overview,
        *(
            _describe(catalog, table, published[table.name], catalog.tables[:index])
            for index, table in enumerate(catalog.tables)
        ),
    ]


def _first_sentence(text: str) -> str:
    found = re.match(r".+?\.(?=\s|$)", text)
    return found[0] if found else text


def _semantics(table: Table) -> list[tuple[str, str]]:
    """Each semantics line as (label, text), in the order the model reads them."""
    lines = [
        (table.partition_date_column, table.timestamp_semantics),
        ("Sessions", table.session_semantics),
        ("Coverage", table.coverage_semantics),
        ("In progress", table.session_in_progress_semantics),
        ("Regular trading hours", table.regular_hours_semantics),
    ]
    return [(label, text) for label, text in lines if text]


def _describe(
    catalog: Catalog, table: Table, partitions: Partitions, earlier: Sequence[Table]
) -> str:
    period = partitions.period
    span = PERIODS.get(period.unit, f"{period.length} days")
    lines = [f"## {catalog.database}.{table.name}", table.grain, f"Key: {', '.join(table.key)}."]
    # A line that an earlier table already has points to it, so that each text is read once.
    same_as: dict[str, list[str]] = {}
    for label, text in _semantics(table):
        source = next((t for t in earlier if (label, text) in _semantics(t)), None)
        if source:
            same_as.setdefault(source.name, []).append(label.lower())
        else:
            lines.append(f"{label}: {text}")
    lines.extend(
        f"The same as in {catalog.database}.{source}: {_listed(labels)}."
        for source, labels in same_as.items()
    )
    lines.extend(
        f"Built from {catalog.database}.{source.source}, joined on {_join(table, source)}. "
        f"{source.description}"
        for source in table.derived_from
    )

    twin = next(
        (t for t in earlier if (t.description, t.columns) == (table.description, table.columns)),
        None,
    )
    if twin:
        lines.append(f"Meaning and columns: the same as {catalog.database}.{twin.name}.")
    else:
        lines.append(f"Meaning: {table.description}")
        lines.append("Columns:")
        lines.extend(f"- {c.name} {c.glue_type}: {c.description}" for c in table.columns)
    lines.append(
        f"Partition key: {table.partition_key} string, YYYY-MM-DD, one partition per {span}. "
        f"The oldest starts on {partitions.first}, the newest on {partitions.latest}. "
        f"{table.partition_description}"
    )
    return _with_column_names("\n".join(lines), catalog, table)


def _listed(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _join(table: Table, derivation: Derivation) -> str:
    """The join condition in SQL."""
    own, source = table.name, derivation.source
    return " AND ".join(
        [f"{own}.{column} = {source}.{other}" for column, other in derivation.on]
        + [
            f"CAST({own}.{column} AS DATE) = CAST(at_timezone(with_timezone("
            f"{source}.{other}, 'UTC'), 'America/New_York') AS DATE)"
            for column, other in derivation.on_new_york_date
        ]
    )


def _with_column_names(text: str, catalog: Catalog, table: Table) -> str:
    """The protocol writes about properties, such as marketTimestamp. SQL needs their columns."""
    names = {
        column.property: column.name
        for described in (*catalog.tables, table)
        for column in described.columns
    }
    words = "|".join(sorted(map(re.escape, names), key=len, reverse=True))
    return re.sub(rf"\b(?:{words})\b", lambda match: names[match[0]], text)
