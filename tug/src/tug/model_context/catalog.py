"""The Athena tables Tug can query and what their rows mean, read from protocol/json-schema.

Tug refuses to start unless every dataset with an athena section is fully described there.
"""

import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .partitions import PartitionPeriod

IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")
PARTITION_FORMAT = "yyyy-MM-dd"


class CatalogError(ValueError):
    """protocol/json-schema does not fully describe a table Tug would query."""


@dataclass(frozen=True)
class Column:
    name: str
    glue_type: str
    property: str
    description: str


@dataclass(frozen=True)
class Derivation:
    """How a table's rows are built from the rows of another table."""

    source: str
    # Pairs of (column, source column) that identify the matching rows.
    on: tuple[tuple[str, str], ...]
    # Pairs where the date in column equals the New York date of the source column.
    on_new_york_date: tuple[tuple[str, str], ...]
    description: str


@dataclass(frozen=True)
class Table:
    dataset_id: str
    name: str
    owner: str
    grain: str
    description: str
    aggregation_period: str
    timestamp: str
    key: tuple[str, ...]
    partition_key: str
    partition_period: PartitionPeriod
    partition_description: str
    columns: tuple[Column, ...]
    timestamp_semantics: str
    session_semantics: str
    coverage_semantics: str
    regular_hours_semantics: str | None = None
    derived_from: tuple[Derivation, ...] = ()


@dataclass(frozen=True)
class Catalog:
    catalog: str
    database: str
    tables: tuple[Table, ...]

    def table(self, name: str) -> Table:
        return next(table for table in self.tables if table.name == name)

    def dataset(self, dataset_id: str) -> Table:
        return next(table for table in self.tables if table.dataset_id == dataset_id)


def protocol_directory() -> Path:
    configured = os.environ.get("TUG_PROTOCOL_DIR")
    if configured:
        return Path(configured)
    # A source checkout: stream-lines/tug/src/tug/model_context/catalog.py
    return Path(__file__).resolve().parents[4] / "protocol" / "json-schema"


def load_catalog(directory: Path | None = None) -> Catalog:
    directory = directory or protocol_directory()

    def read(name: str) -> Any:
        path = directory / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CatalogError(f"Cannot read {path}: {error}") from error

    return catalog_from_protocol(read("datasets.json"), read)


def catalog_from_protocol(registry: Mapping[str, Any], schema: Callable[[str], Any]) -> Catalog:
    datasets = _object(registry.get("datasets"), "datasets.json datasets")
    queryable = {
        dataset_id: _object(dataset, f"datasets.json {dataset_id}")
        for dataset_id, dataset in datasets.items()
        if isinstance(dataset, Mapping) and "athena" in dataset
    }
    if not queryable:
        raise CatalogError("datasets.json has no dataset with an athena section")

    locations = {
        (
            _text(dataset["athena"].get("catalog"), f"{dataset_id} athena.catalog"),
            _text(dataset["athena"].get("database"), f"{dataset_id} athena.database"),
        )
        for dataset_id, dataset in queryable.items()
    }
    if len(locations) != 1:
        raise CatalogError(f"Tug queries one Glue database, but datasets.json uses {locations}")
    ((catalog, database),) = locations
    if not IDENTIFIER.fullmatch(database):
        raise CatalogError(f"athena.database {database} is not a plain lowercase identifier")

    mappings = _object(registry.get("influxMappings"), "datasets.json influxMappings")
    tables = {
        dataset_id: _table(dataset_id, dataset, mappings, schema)
        for dataset_id, dataset in queryable.items()
    }
    names = [table.name for table in tables.values()]
    if len(names) != len(set(names)):
        raise CatalogError(f"datasets.json gives two datasets the same Athena table: {names}")

    linked = tuple(
        _with_derivations(table, queryable[table.dataset_id], datasets, tables)
        for table in tables.values()
    )
    return Catalog(catalog=catalog, database=database, tables=linked)


def _table(
    dataset_id: str,
    dataset: Mapping[str, Any],
    mappings: Mapping[str, Any],
    schema_of: Callable[[str], Any],
) -> Table:
    where = f"datasets.json {dataset_id}"
    athena = _object(dataset.get("athena"), f"{where} athena")
    schema_name = _text(dataset.get("schema"), f"{where} schema")
    schema = _object(schema_of(schema_name), schema_name)
    properties = _object(schema.get("properties"), f"{schema_name} properties")

    columns = []
    for spec in _list(athena.get("columns"), f"{where} athena.columns"):
        spec = _object(spec, f"{where} athena.columns entry")
        property_name = _text(spec.get("property"), f"{where} athena column property")
        name = _text(spec.get("name"), f"{where} athena column name")
        if property_name not in properties:
            raise CatalogError(f"{where} maps {property_name}, which {schema_name} does not define")
        if not IDENTIFIER.fullmatch(name):
            raise CatalogError(f"{where} column {name} is not a plain lowercase identifier")
        columns.append(
            Column(
                name=name,
                glue_type=_text(spec.get("glueType"), f"{where} {name} glueType"),
                property=property_name,
                description=_text(
                    _object(properties[property_name], f"{schema_name} {property_name}").get(
                        "description"
                    ),
                    f"{schema_name} {property_name} description",
                ),
            )
        )
    by_property = {column.property: column for column in columns}
    if len(by_property) != len(columns) or len({c.name for c in columns}) != len(columns):
        raise CatalogError(f"{where} maps a property or column name twice")
    unmapped = [p for p in _list(schema.get("required", []), "required") if p not in by_property]
    if unmapped:
        raise CatalogError(f"{where} has no Athena column for required properties {unmapped}")

    def column_of(property_name: object, what: str) -> Column:
        if not isinstance(property_name, str) or property_name not in by_property:
            raise CatalogError(f"{where} {what} {property_name} has no Athena column")
        return by_property[property_name]

    mapping_name = _text(
        _object(dataset.get("influx"), f"{where} influx").get("mapping"), f"{where} influx.mapping"
    )
    mapping = _object(mappings.get(mapping_name), f"influxMappings {mapping_name}")
    timestamp = column_of(
        _object(mapping.get("timestamp"), f"influxMappings {mapping_name} timestamp").get(
            "property"
        ),
        "timestamp",
    )
    if timestamp.glue_type != "timestamp":
        raise CatalogError(
            f"{where} timestamp column {timestamp.name} must have glueType timestamp"
        )
    key = tuple(column_of(p, "key").name for p in _list(dataset.get("key"), f"{where} key"))
    if not key:
        raise CatalogError(f"{where} key must name at least one property")

    partition_keys = _list(athena.get("partitionKeys"), f"{where} athena.partitionKeys")
    if len(partition_keys) != 1:
        raise CatalogError(f"{where} must have exactly one athena partition key")
    partition = _object(partition_keys[0], f"{where} partition key")
    partition_key = _text(partition.get("name"), f"{where} partition key name")
    if (
        not IDENTIFIER.fullmatch(partition_key)
        or partition_key in {column.name for column in columns}
        or partition.get("glueType") != "string"
        or partition.get("format") != PARTITION_FORMAT
    ):
        raise CatalogError(
            f"{where} partition key must be a new identifier of glueType string "
            f"and format {PARTITION_FORMAT}"
        )
    try:
        period = PartitionPeriod.parse(
            _text(athena.get("partitionPeriod"), f"{where} athena.partitionPeriod")
        )
    except ValueError as error:
        raise CatalogError(f"{where} athena.partitionPeriod: {error}") from error

    regular_hours = dataset.get("regularTradingHoursSemantics")
    return Table(
        dataset_id=dataset_id,
        name=_text(athena.get("table"), f"{where} athena.table"),
        owner=_text(athena.get("owner"), f"{where} athena.owner"),
        grain=_text(dataset.get("grain"), f"{where} grain"),
        description=_text(schema.get("description"), f"{schema_name} description"),
        aggregation_period=_text(dataset.get("aggregationPeriod"), f"{where} aggregationPeriod"),
        timestamp=timestamp.name,
        key=key,
        partition_key=partition_key,
        partition_period=period,
        partition_description=_text(
            partition.get("description"), f"{where} partition key description"
        ),
        columns=tuple(columns),
        timestamp_semantics=_text(dataset.get("timestampSemantics"), f"{where} timestampSemantics"),
        session_semantics=_text(dataset.get("sessionSemantics"), f"{where} sessionSemantics"),
        coverage_semantics=_text(dataset.get("coverageSemantics"), f"{where} coverageSemantics"),
        regular_hours_semantics=(
            None
            if regular_hours is None
            else _text(regular_hours, f"{where} regularTradingHoursSemantics")
        ),
    )


def _with_derivations(
    table: Table,
    dataset: Mapping[str, Any],
    datasets: Mapping[str, Any],
    tables: Mapping[str, Table],
) -> Table:
    where = f"datasets.json {table.dataset_id} derivedFrom"
    derivations = []
    for source_id, spec in _object(dataset.get("derivedFrom", {}), where).items():
        if source_id not in datasets:
            raise CatalogError(f"{where} names unknown dataset {source_id}")
        source = tables.get(source_id)
        if source is None:
            # Tug cannot query a source without an athena section.
            continue
        spec = _object(spec, f"{where} {source_id}")
        on, on_new_york_date = (
            _column_pairs(spec.get(field, []), table, source, f"{where} {source_id} {field}")
            for field in ("on", "onNewYorkDate")
        )
        if not on and not on_new_york_date:
            raise CatalogError(f"{where} {source_id} must join on at least one property")
        derivations.append(
            Derivation(
                source=source.name,
                on=on,
                on_new_york_date=on_new_york_date,
                description=_text(spec.get("description"), f"{where} {source_id} description"),
            )
        )
    return replace(table, derived_from=tuple(derivations))


def _column_pairs(
    properties: object, table: Table, source: Table, where: str
) -> tuple[tuple[str, str], ...]:
    pairs = []
    for property_name in _list(properties, where):
        pair = tuple(
            next((c.name for c in side.columns if c.property == property_name), None)
            for side in (table, source)
        )
        if None in pair:
            raise CatalogError(f"{where} joins on {property_name}, which a side lacks")
        pairs.append((str(pair[0]), str(pair[1])))
    return tuple(pairs)


def _object(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CatalogError(f"{what} must be an object")
    return value


def _list(value: object, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise CatalogError(f"{what} must be a list")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{what} must be a nonempty string")
    return value
