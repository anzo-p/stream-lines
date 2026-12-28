"""A one-table catalog, Glue clients that publish catalog tables as the protocol describes them,
and readers of Tug's streamed replies that check them against the protocol."""

import json
import logging
from collections.abc import Sequence
from datetime import date
from typing import Any
from unittest.mock import Mock

from botocore.exceptions import ClientError
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from werkzeug.test import TestResponse

from tug.invocation import INVOCATION_COMPLETED, MODEL_CALL_COMPLETED
from tug.model_context.catalog import Catalog, Column, Table, protocol_directory
from tug.model_context.partitions import PartitionPeriod

FIRST = date(2026, 6, 1)
LATEST = date(2026, 12, 1)


def bars_catalog() -> Catalog:
    columns = (
        Column("market_timestamp", "timestamp", "marketTimestamp", "UTC start of the bar."),
        Column("ticker", "string", "ticker", "Security ticker symbol."),
    )
    table = Table(
        dataset_id="securities-semi-hourly-prices",
        name="bars",
        owner="floorist",
        grain="One 30-minute bar per security.",
        description="Price bars.",
        partition_date_column="market_timestamp",
        key=("market_timestamp", "ticker"),
        partition_key="partition_start",
        partition_period=PartitionPeriod.parse("P1M"),
        partition_description="UTC date on which the partition starts.",
        columns=columns,
        timestamp_semantics="UTC start of the window.",
        session_semantics="New York session date.",
        coverage_semantics="Rows only for windows with trades.",
    )
    return Catalog(catalog="AwsDataCatalog", database="markets", tables=(table,))


def glue_table(table: Table, first: date = FIRST, latest: date = LATEST) -> dict[str, Any]:
    period = table.partition_period
    key = table.partition_key
    # Floorist keys partitions by their start: the 1st of a month, January 1, or every N days.
    first = period.start_of(first, first)
    return {
        "Name": table.name,
        "StorageDescriptor": {
            "Columns": [{"Name": column.name, "Type": column.glue_type} for column in table.columns]
        },
        "PartitionKeys": [{"Name": key, "Type": "string"}],
        "Parameters": {
            "projection.enabled": "true",
            f"projection.{key}.type": "date",
            f"projection.{key}.format": "yyyy-MM-dd",
            f"projection.{key}.range": f"{first},{period.start_of(latest, first)}",
            f"projection.{key}.interval": str(period.length),
            f"projection.{key}.interval.unit": period.unit,
        },
    }


def published_glue(catalog: Catalog, **tables: dict[str, Any] | None) -> Mock:
    """A Glue client serving each catalog table, with keyword arguments replacing or removing some."""
    served: dict[str, dict[str, Any] | None] = {
        table.name: glue_table(table) for table in catalog.tables
    }
    served.update(tables)

    def get_table(*, DatabaseName: str, Name: str) -> dict[str, Any]:
        table = served.get(Name) if DatabaseName == catalog.database else None
        if table is None:
            raise ClientError({"Error": {"Code": "EntityNotFoundException"}}, "GetTable")
        return {"Table": table}

    glue = Mock()
    glue.get_table.side_effect = get_table
    return glue


def server_sent_events(text: str) -> list[tuple[str, Any]]:
    """Each event's name and data, from a body of server-sent events."""
    events = []
    for block in filter(None, text.split("\n\n")):
        name, data = block.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


PROTOCOL = "file:///protocol/conversations/"


def protocol_file(name: str) -> Any:
    return json.loads((protocol_directory() / "conversations" / name).read_text(encoding="utf-8"))


_PROTOCOL_FILES = (
    Registry()
    .with_resources(
        (PROTOCOL + name, DRAFT202012.create_resource(protocol_file(name)))
        for name in ("reply-stream.v1.schema.json", "equity-research-agent-api.v1.json")
    )
    .crawl()
)


def check_fits(shape: str, value: Any) -> None:
    """Raises, naming what differs, if the value does not fit a shape of the protocol, such as
    `equity-research-agent-api.v1.json#/components/schemas/Question`."""
    Draft202012Validator({"$ref": PROTOCOL + shape}, registry=_PROTOCOL_FILES).validate(value)


def reply_stream_events(response: TestResponse) -> list[tuple[str, Any]]:
    """Tug's streamed answer, with each event checked against the protocol."""
    if (response.status_code, response.mimetype) != (200, "text/event-stream"):
        raise AssertionError(f"Tug replied {response.status_code} {response.mimetype}, not events")
    events = server_sent_events(response.get_data(as_text=True))
    for name, data in events:
        check_fits("reply-stream.v1.schema.json", {"event": name, "data": data})
    return events


def completion_line(records: Sequence[logging.LogRecord]) -> dict[str, Any]:
    """Tug's summary of the request among its logged lines."""
    lines = (json.loads(record.getMessage()) for record in records)
    return next(line for line in lines if line["event"] == INVOCATION_COMPLETED)


def model_call_lines(records: Sequence[logging.LogRecord]) -> list[dict[str, Any]]:
    lines = (json.loads(record.getMessage()) for record in records)
    return [line for line in lines if line["event"] == MODEL_CALL_COMPLETED]
