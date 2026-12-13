"""Where Beacons keeps its files: raw replies as JSON, and tables as archives of Parquet files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


class S3JsonStore:
    """Keeps JSON payloads in S3 under stable object keys."""

    def __init__(self, bucket: str, prefix: str, client: S3Client) -> None:
        if not bucket.strip():
            raise ValueError("bucket must be non-empty.")

        self._bucket = bucket.strip()
        self._prefix = prefix
        self._client = client

    def write_json(self, key_parts: tuple[str, ...], payload: Mapping[str, Any]) -> str:
        """Write a JSON payload and return the S3 object key."""

        key = _join_key(self._prefix, *key_parts)
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
        )
        return key

    def read_json(self, key_parts: tuple[str, ...]) -> Any:
        """Read a JSON payload."""

        key = _join_key(self._prefix, *key_parts)
        return json.loads(self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read())

    def file_names(self, folder: str) -> set[str]:
        """The names of the files in a folder."""

        folder_key = _join_key(self._prefix, folder) + "/"
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=folder_key
        )
        return {
            stored["Key"].removeprefix(folder_key)
            for page in pages
            for stored in page.get("Contents", [])
        }


class S3Archive:
    """Keeps the files of one table in S3."""

    def __init__(self, bucket: str, prefix: str, table: str, client: S3Client) -> None:
        self._bucket = bucket
        self._folder = _join_key(prefix, table)
        self._client = client

    def url(self, key: str) -> str:
        """Where a file can be read from."""

        return f"s3://{self._bucket}/{self._folder}/{key}"

    def write_new(self, key: str, content: bytes) -> None:
        """Write a file that must not exist yet."""

        self._client.put_object(
            Bucket=self._bucket,
            Key=f"{self._folder}/{key}",
            Body=content,
            ContentType="text/plain" if key.endswith(".txt") else "application/octet-stream",
            IfNoneMatch="*",
        )


class LocalArchive:
    """Keeps the files of one table in a local folder."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder.resolve()

    def url(self, key: str) -> str:
        """Where a file can be read from."""

        return str(self._folder / key)

    def write_new(self, key: str, content: bytes) -> None:
        """Write a file that must not exist yet."""

        path = self._folder / key
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as new_file:
            new_file.write(content)


def _join_key(*parts: str) -> str:
    clean_parts = [part.strip("/") for part in parts if part.strip("/")]
    if not clean_parts:
        raise ValueError("An S3 key must have at least one non-empty part.")
    return "/".join(clean_parts)
