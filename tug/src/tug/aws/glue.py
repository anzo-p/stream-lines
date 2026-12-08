from typing import Any

from ..model_context.datasets.semi_hourly_bar.partitions import (
    PARTITION_KEY,
    BarPartitions,
    parse_iso_date,
)


def get_table_metadata(
    client: Any, database: str, name: str
) -> tuple[tuple[tuple[str, str], ...], BarPartitions | None]:
    table = client.get_table(DatabaseName=database, Name=name)["Table"]
    fields = [*table["StorageDescriptor"]["Columns"], *table.get("PartitionKeys", [])]
    columns = tuple((field["Name"], field["Type"]) for field in fields)
    return columns, partition_projection(table)


def partition_projection(table: dict[str, Any]) -> BarPartitions | None:
    key = next(
        (key for key in table.get("PartitionKeys", ()) if key["Name"] == PARTITION_KEY), None
    )
    if key is None:
        return None

    settings = table.get("Parameters", {})
    prefix = f"projection.{PARTITION_KEY}."
    if (
        key.get("Type") != "string"
        or settings.get("projection.enabled") != "true"
        or settings.get(prefix + "type") != "date"
        or settings.get(prefix + "format") != "yyyy-MM-dd"
    ):
        return BarPartitions()
    try:
        first, last = (
            parse_iso_date(bound.strip()) for bound in settings[prefix + "range"].split(",")
        )
        interval = int(settings[prefix + "interval"])
        unit = settings[prefix + "interval.unit"]
    except (KeyError, ValueError):
        return BarPartitions()

    if first <= last:
        if unit == "MONTHS" and interval == 1 and first.day == last.day == 1:
            return BarPartitions(first, last)
        if unit == "DAYS" and interval > 0 and (last - first).days % interval == 0:
            return BarPartitions(first, last, interval)
    return BarPartitions()
