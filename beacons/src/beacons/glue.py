"""The Glue table through which Athena reads a dataset, defined like the tables of Floorist."""

from __future__ import annotations

from typing import TYPE_CHECKING

from beacons.datasets import PARTITION_KEY, Dataset
from beacons.release import SNAPSHOTS_FOLDER, Archive, Snapshot

if TYPE_CHECKING:
    from mypy_boto3_glue import GlueClient
    from mypy_boto3_glue.type_defs import TableInputTypeDef

INPUT_FORMAT = "org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat"
OUTPUT_FORMAT = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"
SERDE = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"


class GlueTableError(RuntimeError):
    """Raised when the Glue table can not be updated safely."""


class GlueTable:
    """The Glue table of a dataset. Beacons owns it and writes all of it on each publication."""

    def __init__(self, dataset: Dataset, archive: Archive, client: GlueClient) -> None:
        self._dataset = dataset
        self._archive = archive
        self._client = client
        self._name = f"{dataset.database}.{dataset.table}"

    def current_version(self) -> str | None:
        """The version of the table, or None if Glue does not have it yet."""

        try:
            table = self._client.get_table(
                DatabaseName=self._dataset.database, Name=self._dataset.table
            )["Table"]
        except self._client.exceptions.EntityNotFoundException:
            return None

        location = table.get("StorageDescriptor", {}).get("Location", "")
        if not location.startswith(self._archive.url(SNAPSHOTS_FOLDER)):
            raise GlueTableError(f"{self._name} reads {location}, which Beacons did not write.")
        return table["VersionId"]

    def select(self, snapshot: Snapshot, replaced_version: str | None) -> None:
        """Make Athena read a snapshot, unless the table has changed since replaced_version."""

        exceptions = self._client.exceptions
        try:
            if replaced_version is None:
                self._client.create_table(
                    DatabaseName=self._dataset.database, TableInput=self._definition(snapshot)
                )
            else:
                self._client.update_table(
                    DatabaseName=self._dataset.database,
                    TableInput=self._definition(snapshot),
                    VersionId=replaced_version,
                    SkipArchive=True,
                )
        except (exceptions.AlreadyExistsException, exceptions.ConcurrentModificationException):
            raise GlueTableError(
                f"{self._name} was changed by another run. Publish again."
            ) from None

    def _definition(self, snapshot: Snapshot) -> TableInputTypeDef:
        key = PARTITION_KEY["name"]
        location = self._archive.url(snapshot.folder)
        return {
            "Name": self._dataset.table,
            "Description": self._dataset.description,
            "TableType": "EXTERNAL_TABLE",
            "PartitionKeys": [{"Name": key, "Type": PARTITION_KEY["glueType"]}],
            "StorageDescriptor": {
                "Columns": [
                    {"Name": column.name, "Type": column.glue_type, "Comment": column.comment}
                    for column in self._dataset.columns
                ],
                "Location": location,
                "InputFormat": INPUT_FORMAT,
                "OutputFormat": OUTPUT_FORMAT,
                "SerdeInfo": {"SerializationLibrary": SERDE},
            },
            "Parameters": {
                "classification": "parquet",
                "projection.enabled": "true",
                f"projection.{key}.type": "date",
                f"projection.{key}.format": PARTITION_KEY["format"],
                f"projection.{key}.range": f"{snapshot.first_partition},{snapshot.last_partition}",
                f"projection.{key}.interval": "1",
                f"projection.{key}.interval.unit": "YEARS",
                "storage.location.template": f"{location}{key}=${{{key}}}/",
            },
        }
