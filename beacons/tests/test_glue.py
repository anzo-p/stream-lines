from collections.abc import Iterator
from datetime import date
from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber
from mypy_boto3_glue import GlueClient

from beacons.datasets import load_dataset
from beacons.glue import GlueTable, GlueTableError
from beacons.release import Snapshot

DATASET = load_dataset("company-income-statements")
DATABASE = "stream_lines_equity_research"
ARCHIVE_URL = "s3://market-data/parquet/company_income_statements/"
SNAPSHOT = Snapshot("snapshots/new/", date(2006, 1, 1), date(2026, 1, 1))


class FakeArchive:
    def url(self, key: str) -> str:
        return f"{ARCHIVE_URL}{key}"

    def write_new(self, key: str, content: bytes) -> None:
        raise AssertionError("The Glue table writes no files.")


@pytest.fixture
def client() -> GlueClient:
    return boto3.client(
        "glue", region_name="eu-north-1", aws_access_key_id="x", aws_secret_access_key="x"
    )


@pytest.fixture
def glue(client: GlueClient) -> Iterator[Stubber]:
    """Checks each request against the Glue API and answers it. Nothing leaves the machine."""

    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def table(client: GlueClient, glue: Stubber) -> GlueTable:
    return GlueTable(DATASET, FakeArchive(), client)


def definition(location: str) -> dict[str, Any]:
    return {
        "Name": "company_income_statements",
        "Description": DATASET.description,
        "TableType": "EXTERNAL_TABLE",
        "PartitionKeys": [{"Name": "partition_start", "Type": "string"}],
        "StorageDescriptor": {
            "Columns": [
                {"Name": column.name, "Type": column.glue_type, "Comment": column.comment}
                for column in DATASET.columns
            ],
            "Location": location,
            "InputFormat": "org.apache.hadoop.hive.ql.io.SymlinkTextInputFormat",
            "OutputFormat": "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
            "SerdeInfo": {
                "SerializationLibrary": (
                    "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
                )
            },
        },
        "Parameters": {
            "classification": "parquet",
            "projection.enabled": "true",
            "projection.partition_start.type": "date",
            "projection.partition_start.format": "yyyy-MM-dd",
            "projection.partition_start.range": "2006-01-01,2026-01-01",
            "projection.partition_start.interval": "1",
            "projection.partition_start.interval.unit": "YEARS",
            "storage.location.template": f"{location}partition_start=${{partition_start}}/",
        },
    }


def test_missing_table_is_created(glue: Stubber, table: GlueTable) -> None:
    glue.add_client_error("get_table", "EntityNotFoundException")
    glue.add_response(
        "create_table",
        {},
        {"DatabaseName": DATABASE, "TableInput": definition(f"{ARCHIVE_URL}snapshots/new/")},
    )

    version = table.current_version()
    assert version is None
    table.select(SNAPSHOT, version)


def test_own_table_is_updated(glue: Stubber, table: GlueTable) -> None:
    current = {
        "Name": "company_income_statements",
        "VersionId": "7",
        "StorageDescriptor": {"Location": f"{ARCHIVE_URL}snapshots/old/"},
    }
    glue.add_response(
        "get_table",
        {"Table": current},
        {"DatabaseName": DATABASE, "Name": "company_income_statements"},
    )
    glue.add_response(
        "update_table",
        {},
        {
            "DatabaseName": DATABASE,
            "TableInput": definition(f"{ARCHIVE_URL}snapshots/new/"),
            "VersionId": "7",
            "SkipArchive": True,
        },
    )

    version = table.current_version()
    assert version == "7"
    table.select(SNAPSHOT, version)


def test_table_of_another_archive_is_left_alone(glue: Stubber, table: GlueTable) -> None:
    other = {"Name": "x", "VersionId": "1", "StorageDescriptor": {"Location": "s3://other/data/"}}
    glue.add_response("get_table", {"Table": other}, {"DatabaseName": ANY, "Name": ANY})

    with pytest.raises(GlueTableError, match="s3://other/data/, which Beacons did not write"):
        table.current_version()


@pytest.mark.parametrize(
    ("version", "request_name", "error"),
    [
        (None, "create_table", "AlreadyExistsException"),
        ("7", "update_table", "ConcurrentModificationException"),
    ],
)
def test_change_by_another_run_is_not_overwritten(
    glue: Stubber, table: GlueTable, version: str | None, request_name: str, error: str
) -> None:
    glue.add_client_error(request_name, error)

    with pytest.raises(GlueTableError, match="changed by another run"):
        table.select(SNAPSHOT, version)
