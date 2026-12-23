"""A one-table catalog, Glue clients that publish catalog tables as the protocol describes them,
and readers of Tug's streamed replies that check them against the protocol."""

import json
from datetime import date
from typing import Any
from unittest.mock import Mock

from botocore.exceptions import ClientError
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from werkzeug.test import TestResponse

from tug.model_context.catalog import Catalog, Column, Description, Table, protocol_directory
from tug.model_context.partitions import PartitionPeriod

FIRST = date(2026, 6, 1)
LATEST = date(2026, 12, 1)


def bars_catalog() -> Catalog:
    columns = (
        Column(
            "market_timestamp", "timestamp", "marketTimestamp", Description("UTC start of the bar.")
        ),
        Column("ticker", "string", "ticker", Description("Security ticker symbol.")),
    )
    table = Table(
        dataset_id="securities-semi-hourly-prices",
        name="bars",
        owner="floorist",
        grain=Description("One 30-minute bar per security."),
        description=Description("Price bars."),
        partition_date_column="market_timestamp",
        key=("market_timestamp", "ticker"),
        partition_key="partition_start",
        partition_period=PartitionPeriod.parse("P1M"),
        partition_description=Description("UTC date on which the partition starts."),
        columns=columns,
        timestamp_semantics=Description("UTC start of the window."),
        session_semantics=Description("New York session date."),
        coverage_semantics=Description("Rows only for windows with trades."),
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
