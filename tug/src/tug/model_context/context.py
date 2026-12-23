"""The system prompt: the tables as protocol/datasets describes them, the rules and examples."""

import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any

from . import instructions
from .catalog import Catalog, Derivation, DescriptionStyle, Measure, Table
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
    max_query_attempts: int,
    style: DescriptionStyle,
    max_python_sessions: int | None = None,
    today: date | None = None,
) -> str:
    today = today or datetime.now(timezone.utc).date()
    sections = [instructions.TOOL_SELECTION]
    if any(tool["name"] == RUN_PYTHON_TOOL for tool in tools):
        sections.append(instructions.python_analysis(max_python_sessions))
    sections.append("# Tables")
    sections.extend(describe_tables(catalog, published, style))
    if measures := describe_measures(catalog, style):
        sections.append(measures)
    sections.append(f"# Writing SQL\n\nToday's UTC date is {today.isoformat()}.")
    date_columns = sorted({table.partition_date_column for table in catalog.tables})
    sections.append(
        instructions.SQL_RULES.format(
            max_rows=max_rows,
            max_query_attempts=max_query_attempts,
            date_columns=" or ".join(date_columns),
        )
    )
    examples = [
        f"{question}:\n```sql\n{sql}\n```" for question, sql in example_queries(catalog, today)
    ]
    if examples:
        sections.extend([f"# Example queries\n\n{instructions.EXAMPLES}", *examples])
    sections.append(f"# Answering\n\n{instructions.ANSWER}")
    return "\n\n".join(sections)


def describe_measures(catalog: Catalog, style: DescriptionStyle) -> str | None:
    """The calculated measures that the catalog's columns can calculate, or None without any."""
    if catalog.calculated_measures is None:
        return None
    available = {column.name for table in catalog.tables for column in table.columns}
    calculable: list[Measure] = []
    remaining = list(catalog.calculated_measures.measures)
    while found := [measure for measure in remaining if measure.parts <= available]:
        calculable.extend(found)
        available |= {measure.name for measure in found}
        remaining = [measure for measure in remaining if measure not in found]
    if not calculable:
        return None
    order = [measure.name for measure in catalog.calculated_measures.measures]
    lines = []
    for measure in sorted(calculable, key=lambda measure: order.index(measure.name)):
        line = f"- {measure.name}"
        if measure.also_called:
            line += f" ({', '.join(measure.also_called)})"
        line += f" = {measure.formula}"
        if measure.description:
            line += f". {measure.description.in_style(style)}"
        lines.append(line)
    return "\n\n".join(
        [
            "# Calculated measures",
            catalog.calculated_measures.description.in_style(style),
            "\n".join(lines),
        ]
    )


def describe_tables(
    catalog: Catalog, published: Mapping[str, Partitions], style: DescriptionStyle
) -> list[str]:
    """Each table as the model reads it: its meaning, columns and the dates it covers."""
    return [
        _describe(catalog, table, published[table.name], catalog.tables[:index], style)
        for index, table in enumerate(catalog.tables)
    ]


def _describe(
    catalog: Catalog,
    table: Table,
    partitions: Partitions,
    earlier: Sequence[Table],
    style: DescriptionStyle,
) -> str:
    period = partitions.period
    span = PERIODS.get(period.unit, f"{period.length} days")
    lines = [
        f"## {catalog.database}.{table.name}",
        table.grain.in_style(style),
        f"Key: {', '.join(table.key)}.",
    ]
    if table.timestamp_semantics:
        lines.append(f"{table.partition_date_column}: {table.timestamp_semantics.in_style(style)}")
    if table.session_semantics:
        lines.append(f"Sessions: {table.session_semantics.in_style(style)}")
    lines.append(f"Coverage: {table.coverage_semantics.in_style(style)}")
    if table.regular_hours_semantics:
        lines.append(f"Regular trading hours: {table.regular_hours_semantics.in_style(style)}")
    lines.extend(
        f"Built from {catalog.database}.{source.source}, joined on {_join(table, source)}. "
        f"{source.description.in_style(style)}"
        for source in table.derived_from
    )

    twin = next(
        (t for t in earlier if (t.description, t.columns) == (table.description, table.columns)),
        None,
    )
    if twin:
        lines.append(f"Meaning and columns: the same as {catalog.database}.{twin.name}.")
    else:
        lines.append(f"Meaning: {table.description.in_style(style)}")
        lines.append("Columns:")
        lines.extend(
            f"- {c.name} {c.glue_type}: {c.description.in_style(style)}" for c in table.columns
        )
    lines.append(
        f"Partition key: {table.partition_key} string, YYYY-MM-DD, one partition per {span}. "
        f"The oldest starts on {partitions.first}, the newest on {partitions.latest}. "
        f"{table.partition_description.in_style(style)}"
    )
    return _with_column_names("\n".join(lines), catalog, table)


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
