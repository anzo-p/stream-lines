"""Check that Glue serves each catalog table as the protocol describes it, and read what is published."""

from collections.abc import Mapping
from typing import Any

from .catalog import PARTITION_FORMAT, Catalog, Table
from .partitions import Partitions, parse_iso_date


class CatalogMismatch(Exception):
    """Glue disagrees with protocol/json-schema, so Tug cannot trust its tables."""


def published_partitions(
    catalog: Catalog, glue_tables: Mapping[str, Mapping[str, Any] | None]
) -> dict[str, Partitions]:
    """Partitions by table name. Raises CatalogMismatch naming every table Glue disagrees on."""
    published = {}
    problems = []
    for table in catalog.tables:
        try:
            published[table.name] = _published(
                table, f"{catalog.database}.{table.name}", glue_tables.get(table.name)
            )
        except CatalogMismatch as problem:
            problems.append(str(problem))
    if problems:
        raise CatalogMismatch(" ".join(problems))
    return published


def _published(table: Table, name: str, glue: Mapping[str, Any] | None) -> Partitions:
    if glue is None:
        raise CatalogMismatch(f"Glue has no table {name}. Publish it with {table.owner}.")

    glue_columns = {
        column.get("Name"): str(column.get("Type")).lower()
        for column in glue.get("StorageDescriptor", {}).get("Columns", [])
    }
    columns = {column.name: column.glue_type.lower() for column in table.columns}
    if glue_columns != columns:
        missing = [column for column in columns if column not in glue_columns]
        extra = [column for column in glue_columns if column not in columns]
        retyped = [
            f"{column} is {glue_columns[column]}, not {kind}"
            for column, kind in columns.items()
            if column in glue_columns and glue_columns[column] != kind
        ]
        differences = [
            *([f"missing {', '.join(missing)}"] if missing else []),
            *([f"extra {', '.join(str(column) for column in extra)}"] if extra else []),
            *retyped,
        ]
        raise CatalogMismatch(
            f"Glue table {name} has other columns than datasets.json: {'; '.join(differences)}."
        )

    keys = [
        (key.get("Name"), str(key.get("Type")).lower()) for key in glue.get("PartitionKeys", [])
    ]
    if not keys:
        raise CatalogMismatch(
            f"Glue table {name} has no published partitions. Publish it with {table.owner}."
        )
    if keys != [(table.partition_key, "string")]:
        raise CatalogMismatch(
            f"Glue table {name} is partitioned by {keys}, not by {table.partition_key} string."
        )

    period = table.partition_period
    settings = glue.get("Parameters", {})
    prefix = f"projection.{table.partition_key}."
    expected = {
        "projection.enabled": "true",
        prefix + "type": "date",
        prefix + "format": PARTITION_FORMAT,
        prefix + "interval": str(period.length),
        prefix + "interval.unit": period.unit,
    }
    different = [
        f"{key}={settings.get(key)}"
        for key, value in expected.items()
        if settings.get(key) != value
    ]
    if different:
        raise CatalogMismatch(
            f"Glue table {name} does not project {period} partitions as datasets.json says: "
            f"{', '.join(different)}."
        )

    try:
        first, latest = (
            parse_iso_date(bound.strip()) for bound in settings[prefix + "range"].split(",")
        )
    except (KeyError, ValueError) as error:
        raise CatalogMismatch(f"Glue table {name} has no valid {prefix}range.") from error
    if not first <= latest or any(period.start_of(day, first) != day for day in (first, latest)):
        raise CatalogMismatch(
            f"Glue table {name} projects {first} to {latest}, which are not {period} partition starts."
        )
    return Partitions(period, first, latest)
