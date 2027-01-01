"""The Athena tables Tug can query and what their rows mean, read from protocol/datasets.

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
# A table, column or measure named in prose, such as price_change_close.
NAME_IN_TEXT = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
PARTITION_FORMAT = "yyyy-MM-dd"
TIME_TYPES = ("timestamp", "date")


class CatalogError(ValueError):
    """protocol/datasets does not fully describe a table Tug would query."""


@dataclass(frozen=True)
class Column:
    name: str
    glue_type: str
    property: str
    description: str
    # The schema's enum: the only values the column holds. Empty when any value can appear.
    allowed_values: tuple[str, ...] = ()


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
    partition_date_column: str
    key: tuple[str, ...]
    partition_key: str
    partition_period: PartitionPeriod
    partition_description: str
    columns: tuple[Column, ...]
    coverage_semantics: str
    timestamp_semantics: str | None = None
    session_semantics: str | None = None
    regular_hours_semantics: str | None = None
    session_in_progress_semantics: str | None = None
    derived_from: tuple[Derivation, ...] = ()

    @property
    def partition_date_type(self) -> str:
        return next(c.glue_type for c in self.columns if c.name == self.partition_date_column)


@dataclass(frozen=True)
class Measure:
    """A measure that no column holds, and its formula over columns and other measures."""

    name: str
    formula: str
    also_called: tuple[str, ...] = ()
    description: str | None = None
    # A quantity that indicators are built from, such as market_value, rather than an indicator.
    building_block: bool = False

    @property
    def parts(self) -> set[str]:
        return set(IDENTIFIER.findall(self.formula))


@dataclass(frozen=True)
class CalculatedMeasures:
    description: str
    measures: tuple[Measure, ...]


@dataclass(frozen=True)
class MarketIndicator:
    """An indicator that professionals read from data like the tables: how to calculate it from
    them, what it tells and where it falls short."""

    name: str
    calculation: str
    reading: str
    limits: str
    also_called: tuple[str, ...] = ()
    # The column values it names, such as the series ids VIXCLS and VXVCLS.
    series: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return f"{self.calculation} {self.reading} {self.limits}"


@dataclass(frozen=True)
class MarketIndicators:
    description: str
    indicators: tuple[MarketIndicator, ...]


@dataclass(frozen=True)
class Catalog:
    catalog: str
    database: str
    tables: tuple[Table, ...]
    calculated_measures: CalculatedMeasures | None = None
    market_indicators: MarketIndicators | None = None

    def table(self, name: str) -> Table:
        return next(table for table in self.tables if table.name == name)

    def dataset(self, dataset_id: str) -> Table:
        return next(table for table in self.tables if table.dataset_id == dataset_id)


def protocol_directory() -> Path:
    configured = os.environ.get("TUG_PROTOCOL_DIR")
    if configured:
        return Path(configured)
    # A source checkout: stream-lines/tug/src/tug/model_context/catalog.py
    return Path(__file__).resolve().parents[4] / "protocol"


def load_catalog(directory: Path | None = None) -> Catalog:
    directory = directory or protocol_directory() / "datasets"

    def read(name: str) -> Any:
        path = directory / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise CatalogError(f"Cannot read {path}: {error}") from error

    catalog = catalog_from_protocol(read("datasets.json"), read)
    catalog = replace(
        catalog,
        calculated_measures=measures_from_protocol(read("calculated-measures.json"), catalog),
    )
    indicators = market_indicators_from_protocol(read("market-indicators.json"), catalog)
    return replace(catalog, market_indicators=indicators)


def measures_from_protocol(content: Any, catalog: Catalog) -> CalculatedMeasures:
    """The measures of calculated-measures.json, each calculated only from columns and measures."""
    try:
        measures = tuple(
            Measure(
                name,
                measure["formula"],
                tuple(measure.get("alsoCalled", ())),
                measure.get("description"),
                _flag(measure.get("buildingBlock", False), f"{name} buildingBlock"),
            )
            for name, measure in content["measures"].items()
        )
        calculated = CalculatedMeasures(content["description"], measures)
    except (AttributeError, KeyError, TypeError) as error:
        raise CatalogError(f"calculated-measures.json is not as Tug reads it: {error}") from error
    known = {column.name for table in catalog.tables for column in table.columns}
    known |= {measure.name for measure in measures}
    for measure in measures:
        if unknown := measure.parts - known:
            raise CatalogError(
                f"calculated-measures.json: {measure.name} uses {', '.join(sorted(unknown))}, "
                "which are neither columns nor measures."
            )
        if measure.name in measure.parts:
            raise CatalogError(f"calculated-measures.json: {measure.name} uses itself.")
    indicators = {measure.name for measure in measures if not measure.building_block}
    for measure in measures:
        if measure.building_block and (uses := measure.parts & indicators):
            raise CatalogError(
                f"calculated-measures.json: the building block {measure.name} uses "
                f"{', '.join(sorted(uses))}, which are not building blocks."
            )
    return calculated


def market_indicators_from_protocol(content: Any, catalog: Catalog) -> MarketIndicators:
    """The notes of market-indicators.json. Each names only tables, columns and measures that
    exist, and lists the column values it names, such as series ids, that a column allows."""
    where = "market-indicators.json"
    try:
        indicators = tuple(
            MarketIndicator(
                name,
                _text(note["calculation"], f"{where} {name} calculation"),
                _text(note["reading"], f"{where} {name} reading"),
                _text(note["limits"], f"{where} {name} limits"),
                tuple(
                    _text(also, f"{where} {name} alsoCalled")
                    for also in _list(note.get("alsoCalled", []), f"{where} {name} alsoCalled")
                ),
                tuple(
                    _text(value, f"{where} {name} series")
                    for value in _list(note.get("series", []), f"{where} {name} series")
                ),
            )
            for name, note in _object(content.get("indicators"), f"{where} indicators").items()
        )
        described = MarketIndicators(
            _text(content.get("description"), f"{where} description"), indicators
        )
    except (AttributeError, KeyError, TypeError) as error:
        raise CatalogError(f"{where} is not as Tug reads it: {error}") from error
    names = {table.name for table in catalog.tables}
    names |= {column.name for table in catalog.tables for column in table.columns}
    if catalog.calculated_measures is not None:
        names |= {measure.name for measure in catalog.calculated_measures.measures}
    allowed = {
        value
        for table in catalog.tables
        for column in table.columns
        for value in column.allowed_values
    }
    for indicator in indicators:
        if unknown := set(NAME_IN_TEXT.findall(indicator.text)) - names:
            raise CatalogError(
                f"{where}: {indicator.name} names {', '.join(sorted(unknown))}, "
                "which are neither tables, columns nor measures."
            )
        if unknown := set(indicator.series) - allowed:
            raise CatalogError(
                f"{where}: {indicator.name} lists {', '.join(sorted(unknown))}, which no column holds."
            )
        if unnamed := [
            value
            for value in indicator.series
            if not re.search(rf"\b{re.escape(value)}\b", indicator.text)
        ]:
            raise CatalogError(
                f"{where}: {indicator.name} lists {', '.join(unnamed)} without naming it."
            )
    return described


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

    tables = {
        dataset_id: _table(dataset_id, dataset, schema) for dataset_id, dataset in queryable.items()
    }
    names = [table.name for table in tables.values()]
    if len(names) != len(set(names)):
        raise CatalogError(f"datasets.json gives two datasets the same Athena table: {names}")

    linked = tuple(
        _with_derivations(table, queryable[table.dataset_id], datasets, tables)
        for table in tables.values()
    )
    return Catalog(catalog=catalog, database=database, tables=linked)


def _table(dataset_id: str, dataset: Mapping[str, Any], schema_of: Callable[[str], Any]) -> Table:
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
        schema_property = _object(properties[property_name], f"{schema_name} {property_name}")
        columns.append(
            Column(
                name=name,
                glue_type=_text(spec.get("glueType"), f"{where} {name} glueType"),
                property=property_name,
                description=_text(
                    schema_property.get("description"),
                    f"{schema_name} {property_name} description",
                ),
                allowed_values=tuple(
                    _text(value, f"{schema_name} {property_name} enum value")
                    for value in _list(
                        schema_property.get("enum", []), f"{schema_name} {property_name} enum"
                    )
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
    dated_by = column_of(partition.get("property"), "partition key property")
    if dated_by.glue_type not in TIME_TYPES:
        raise CatalogError(
            f"{where} partition key property {dated_by.property} must have "
            f"glueType {' or '.join(TIME_TYPES)}"
        )
    try:
        period = PartitionPeriod.parse(
            _text(athena.get("partitionPeriod"), f"{where} athena.partitionPeriod")
        )
    except ValueError as error:
        raise CatalogError(f"{where} athena.partitionPeriod: {error}") from error

    return Table(
        dataset_id=dataset_id,
        name=_text(athena.get("table"), f"{where} athena.table"),
        owner=_text(athena.get("owner"), f"{where} athena.owner"),
        grain=_text(dataset.get("grain"), f"{where} grain"),
        description=_text(schema.get("description"), f"{schema_name} description"),
        partition_date_column=dated_by.name,
        key=key,
        partition_key=partition_key,
        partition_period=period,
        partition_description=_text(
            partition.get("description"), f"{where} partition key description"
        ),
        columns=tuple(columns),
        coverage_semantics=_text(dataset.get("coverageSemantics"), f"{where} coverageSemantics"),
        timestamp_semantics=(
            _text(dataset.get("timestampSemantics"), f"{where} timestampSemantics")
            if dated_by.glue_type == "timestamp"
            else _optional_text(dataset, "timestampSemantics", where)
        ),
        session_semantics=_optional_text(dataset, "sessionSemantics", where),
        regular_hours_semantics=_optional_text(dataset, "regularTradingHoursSemantics", where),
        session_in_progress_semantics=_session_in_progress_semantics(dataset, athena, where),
    )


def _session_in_progress_semantics(
    dataset: Mapping[str, Any], athena: Mapping[str, Any], where: str
) -> str | None:
    """Floorist exports the rows in progress only when the flag is true, so the model is told
    about them exactly then."""
    included = athena.get("includesSessionInProgress")
    if included is not None and not isinstance(included, bool):
        raise CatalogError(f"{where} athena.includesSessionInProgress must be true or false")
    if included:
        return _text(
            dataset.get("sessionInProgressSemantics"), f"{where} sessionInProgressSemantics"
        )
    if "sessionInProgressSemantics" in dataset:
        raise CatalogError(
            f"{where} has sessionInProgressSemantics, but athena.includesSessionInProgress "
            "is not true"
        )
    return None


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


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise CatalogError(f"{what} must be true or false")
    return value


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{what} must be a nonempty string")
    return value


def _optional_text(dataset: Mapping[str, Any], field: str, where: str) -> str | None:
    value = dataset.get(field)
    return None if value is None else _text(value, f"{where} {field}")
