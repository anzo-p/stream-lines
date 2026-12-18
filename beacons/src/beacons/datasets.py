"""The datasets Beacons writes, as protocol/json-schema describes them."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

# A source checkout: stream-lines/beacons/src/beacons/datasets.py
JSON_SCHEMA_DIRECTORY = Path(__file__).resolve().parents[3] / "protocol" / "json-schema"

ATHENA_SECTION = "athena"
OWNER = "beacons"

# The only partitioning Beacons writes, with the same key as the tables of Floorist.
PARTITION_PERIOD = "P1Y"
PARTITION_KEY = {"name": "partition_start", "glueType": "string", "format": "yyyy-MM-dd"}

# The rules of a schema that Beacons keeps to. With any other rule in a schema it does not start.
SCHEMA_RULES = {"type", "properties", "required", "additionalProperties"}
PROPERTY_RULES = {"type", "format", "minLength", "enum", "pattern"}
ANNOTATIONS = {"$schema", "$id", "title", "description"}

MAX_GLUE_COMMENT_BYTES = 255
MAX_GLUE_DESCRIPTION_BYTES = 2048


class ArrowType(StrEnum):
    """The column types Beacons writes, under their names in datasets.json and Arrow."""

    TEXT = "utf8"
    NUMBER = "float64"
    DATE = "date32"


# The Glue type, JSON Schema type and JSON Schema format that hold the same values.
MATCHING_TYPES = {
    ArrowType.TEXT: ("string", "string", None),
    ArrowType.NUMBER: ("double", "number", None),
    ArrowType.DATE: ("date", "string", "date"),
}


class DatasetError(ValueError):
    """Raised when protocol/json-schema does not describe a dataset as Beacons needs it."""


@dataclass(frozen=True)
class Column:
    """A Parquet and Glue column, and the JSON Schema property it holds."""

    property: str
    name: str
    arrow_type: ArrowType
    glue_type: str
    nullable: bool
    allowed_values: tuple[str | None, ...] | None
    text_pattern: re.Pattern[str] | None
    comment: str


@dataclass(frozen=True)
class Dataset:
    """A dataset Beacons writes, and the Glue table that describes it."""

    id: str
    database: str
    table: str
    description: str
    key: tuple[str, ...]
    columns: tuple[Column, ...]
    partition_property: str


def load_dataset(dataset_id: str, directory: Path = JSON_SCHEMA_DIRECTORY) -> Dataset:
    """Load a dataset. Fails unless its schema and its Athena columns agree."""

    try:
        registry = _read_json(directory / "datasets.json")
        entry = registry["datasets"][dataset_id]
        schema = _read_json(directory / entry["schema"])
        return _parse_dataset(dataset_id, entry, schema)
    except DatasetError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise DatasetError(f"{dataset_id} is not fully described: {error!r}.") from error


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_dataset(dataset_id: str, entry: dict[str, Any], schema: dict[str, Any]) -> Dataset:
    athena = entry[ATHENA_SECTION]
    if athena["owner"] != OWNER:
        raise DatasetError(f"{dataset_id} is owned by {athena['owner']}, not {OWNER}.")
    _check_rules(f"The schema of {dataset_id}", schema, SCHEMA_RULES)

    columns = tuple(_parse_column(column, schema) for column in athena["columns"])
    properties = [column.property for column in columns]
    if sorted(properties) != sorted(schema["properties"]):
        raise DatasetError(f"{dataset_id} must have one column for each schema property.")
    if len({column.name for column in columns}) != len(columns):
        raise DatasetError(f"{dataset_id} uses a column name twice.")

    key = tuple(entry["key"])
    nullable = {column.property for column in columns if column.nullable}
    if not key or not set(key) <= set(properties) - nullable:
        raise DatasetError(f"{dataset_id} must have a key of columns that are never null.")

    description = f"{entry['grain']} {schema['description']}"
    if len(description.encode()) > MAX_GLUE_DESCRIPTION_BYTES:
        raise DatasetError(f"The description of {dataset_id} is too long for Glue.")

    return Dataset(
        id=dataset_id,
        database=athena["database"],
        table=athena["table"],
        description=description,
        key=key,
        columns=columns,
        partition_property=_parse_partition_property(dataset_id, athena, columns),
    )


def _parse_partition_property(
    dataset_id: str, athena: dict[str, Any], columns: tuple[Column, ...]
) -> str:
    (partition_key,) = athena["partitionKeys"]
    if athena["partitionPeriod"] != PARTITION_PERIOD or not (
        PARTITION_KEY.items() <= partition_key.items()
    ):
        raise DatasetError(f"{dataset_id} must be partitioned by {PARTITION_KEY['name']} per year.")

    dates = [c.property for c in columns if c.arrow_type is ArrowType.DATE and not c.nullable]
    if partition_key["property"] not in dates:
        raise DatasetError(f"{dataset_id} must be partitioned by a date that is never null.")
    property_name: str = partition_key["property"]
    return property_name


def _parse_column(column: dict[str, Any], schema: dict[str, Any]) -> Column:
    property_name = column["property"]
    spec = schema["properties"][property_name]
    arrow_type = ArrowType(column["arrowType"])
    glue_type, json_type, json_format = MATCHING_TYPES[arrow_type]

    json_types = [json_type, "null"] if column["nullable"] else json_type
    if spec["type"] != json_types or spec.get("format") != json_format:
        raise DatasetError(f"The schema and the column of {property_name} have different types.")
    _check_rules(property_name, spec, PROPERTY_RULES)
    if "pattern" in spec and arrow_type is not ArrowType.TEXT:
        raise DatasetError(f"Only text can have a pattern, not {property_name}.")
    if spec.get("minLength", 1) != 1:
        raise DatasetError(f"{property_name} can only have a minLength of 1.")
    if column["glueType"] != glue_type:
        raise DatasetError(f"The glueType of {property_name} must be {glue_type}.")
    if property_name not in schema["required"]:
        raise DatasetError(f"{property_name} must be required. Use null for a missing value.")
    if len(spec["description"].encode()) > MAX_GLUE_COMMENT_BYTES:
        raise DatasetError(f"The description of {property_name} is too long for Glue.")

    return Column(
        property=property_name,
        name=column["name"],
        arrow_type=arrow_type,
        glue_type=glue_type,
        nullable=column["nullable"],
        allowed_values=tuple(spec["enum"]) if "enum" in spec else None,
        text_pattern=re.compile(spec["pattern"]) if "pattern" in spec else None,
        comment=spec["description"],
    )


def _check_rules(name: str, schema: dict[str, Any], supported: set[str]) -> None:
    if unsupported := schema.keys() - supported - ANNOTATIONS:
        raise DatasetError(
            f"{name} has a rule Beacons does not check: {', '.join(sorted(unsupported))}."
        )
