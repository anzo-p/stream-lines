import io
from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from mypy_boto3_s3 import S3Client

from beacons.storage import LocalArchive, S3Archive, S3JsonStore


@pytest.fixture
def client() -> S3Client:
    return boto3.client(
        "s3", region_name="eu-north-1", aws_access_key_id="x", aws_secret_access_key="x"
    )


@pytest.fixture
def s3(client: S3Client) -> Iterator[Stubber]:
    """Checks each request against the S3 API and answers it. Nothing leaves the machine."""

    with Stubber(client) as stubber:
        yield stubber
        stubber.assert_no_pending_responses()


def test_store_writes_compact_json_under_prefix(client: S3Client, s3: Stubber) -> None:
    s3.add_response(
        "put_object",
        {},
        {
            "Bucket": "market-data",
            "Key": "alphavantage/INCOME_STATEMENT/IBM.json",
            "Body": b'{"reports":[],"symbol":"IBM"}',
            "ContentType": "application/json",
        },
    )
    store = S3JsonStore("market-data", "/alphavantage/", client)

    key = store.write_json(("INCOME_STATEMENT", "IBM.json"), {"symbol": "IBM", "reports": []})

    assert key == "alphavantage/INCOME_STATEMENT/IBM.json"


def test_store_reads_json(client: S3Client, s3: Stubber) -> None:
    content = b'{"symbol":"IBM"}'
    s3.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(content), len(content))},
        {"Bucket": "market-data", "Key": "alphavantage/INCOME_STATEMENT/IBM.json"},
    )
    store = S3JsonStore("market-data", "alphavantage", client)

    assert store.read_json(("INCOME_STATEMENT", "IBM.json")) == {"symbol": "IBM"}


def test_store_lists_all_pages_of_a_folder(client: S3Client, s3: Stubber) -> None:
    folder = "alphavantage/INCOME_STATEMENT/"
    request = {"Bucket": "market-data", "Prefix": folder}
    s3.add_response(
        "list_objects_v2",
        {"IsTruncated": True, "NextContinuationToken": "2", "Contents": [{"Key": f"{folder}A"}]},
        request,
    )
    s3.add_response(
        "list_objects_v2",
        {"IsTruncated": False, "Contents": [{"Key": f"{folder}B"}]},
        {**request, "ContinuationToken": "2"},
    )
    store = S3JsonStore("market-data", "alphavantage", client)

    assert store.file_names("INCOME_STATEMENT") == {"A", "B"}


def test_store_lists_an_empty_folder(client: S3Client, s3: Stubber) -> None:
    s3.add_response("list_objects_v2", {"IsTruncated": False})

    assert S3JsonStore("market-data", "", client).file_names("INCOME_STATEMENT") == set()


def test_s3_archive_writes_only_new_files(client: S3Client, s3: Stubber) -> None:
    archive = S3Archive("market-data", "parquet", "statements", client)
    for key, content_type in (("a.parquet", "application/octet-stream"), ("b.txt", "text/plain")):
        s3.add_response(
            "put_object",
            {},
            {
                "Bucket": "market-data",
                "Key": f"parquet/statements/{key}",
                "Body": b"content",
                "ContentType": content_type,
                "IfNoneMatch": "*",
            },
        )
        archive.write_new(key, b"content")
    s3.add_client_error("put_object", "PreconditionFailed", http_status_code=412)

    with pytest.raises(ClientError, match="PreconditionFailed"):
        archive.write_new("a.parquet", b"other")
    assert archive.url("a.parquet") == "s3://market-data/parquet/statements/a.parquet"


def test_local_archive_does_not_overwrite(tmp_path: Path) -> None:
    archive = LocalArchive(tmp_path)
    archive.write_new("a/b.txt", b"first")

    with pytest.raises(FileExistsError):
        archive.write_new("a/b.txt", b"second")
    assert Path(archive.url("a/b.txt")).read_bytes() == b"first"
