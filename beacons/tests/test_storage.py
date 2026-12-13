import io
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from mypy_boto3_s3 import S3Client

from beacons.alphavantage import AlphaVantageFunction
from beacons.storage import LocalArchive, S3Archive, S3RawReplies

INCOME_STATEMENT = AlphaVantageFunction.INCOME_STATEMENT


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


def test_replies_are_written_as_compact_json(client: S3Client, s3: Stubber) -> None:
    s3.add_response(
        "put_object",
        {},
        {
            "Bucket": "market-data",
            "Key": "alphavantage/INCOME_STATEMENT/BRK.B.json",
            "Body": b'{"reports":[],"symbol":"BRK-B"}',
            "ContentType": "application/json",
        },
    )
    replies = S3RawReplies("market-data", "alphavantage", client)

    replies.write(INCOME_STATEMENT, "BRK.B", {"symbol": "BRK-B", "reports": []})


def test_replies_are_read_from_where_they_are_written(client: S3Client, s3: Stubber) -> None:
    content = b'{"symbol":"BRK-B"}'
    s3.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(content), len(content))},
        {"Bucket": "market-data", "Key": "alphavantage/INCOME_STATEMENT/BRK.B.json"},
    )
    replies = S3RawReplies("market-data", "alphavantage", client)

    assert replies.read(INCOME_STATEMENT, "BRK.B") == {"symbol": "BRK-B"}


def test_stored_replies_are_listed_from_all_pages(client: S3Client, s3: Stubber) -> None:
    first, second = (datetime(2026, 12, day, tzinfo=UTC) for day in (1, 2))
    folder = "alphavantage/INCOME_STATEMENT/"
    request = {"Bucket": "market-data", "Prefix": folder}
    s3.add_response(
        "list_objects_v2",
        {
            "IsTruncated": True,
            "NextContinuationToken": "2",
            "Contents": [
                {"Key": folder, "LastModified": first},
                {"Key": f"{folder}BRK.B.json", "LastModified": first},
            ],
        },
        request,
    )
    s3.add_response(
        "list_objects_v2",
        {
            "IsTruncated": False,
            "Contents": [{"Key": f"{folder}IBM.json", "LastModified": second}],
        },
        {**request, "ContinuationToken": "2"},
    )
    replies = S3RawReplies("market-data", "alphavantage", client)

    assert replies.stored_at(INCOME_STATEMENT) == {"BRK.B": first, "IBM": second}


def test_nothing_is_stored_before_the_first_reply(client: S3Client, s3: Stubber) -> None:
    s3.add_response("list_objects_v2", {"IsTruncated": False})

    assert S3RawReplies("market-data", "alphavantage", client).stored_at(INCOME_STATEMENT) == {}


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
