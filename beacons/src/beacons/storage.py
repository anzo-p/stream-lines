"""Where Beacons keeps its files: raw replies as JSON, and tables as archives of Parquet files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from beacons.alphavantage import AlphaVantageFunction

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

JSON_SUFFIX = ".json"


class RawReplies(Protocol):
    """The latest reply of each endpoint for each company."""

    def write(
        self, function: AlphaVantageFunction, ticker: str, payload: Mapping[str, Any]
    ) -> None: ...

    def read(self, function: AlphaVantageFunction, ticker: str) -> Any: ...

    def stored_at(self, function: AlphaVantageFunction) -> dict[str, datetime]: ...


class S3RawReplies:
    """Keeps raw replies in S3, as {prefix}/{function}/{ticker}.json."""

    def __init__(self, bucket: str, prefix: str, client: S3Client) -> None:
        self._bucket = bucket
        self._prefix = prefix
        self._client = client

    def write(
        self, function: AlphaVantageFunction, ticker: str, payload: Mapping[str, Any]
    ) -> None:
        """Store a reply in place of the previous one."""

        self._client.put_object(
            Bucket=self._bucket,
            Key=self._folder(function) + ticker + JSON_SUFFIX,
            Body=json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            ContentType="application/json",
        )

    def read(self, function: AlphaVantageFunction, ticker: str) -> Any:
        """Read the stored reply of a company."""

        key = self._folder(function) + ticker + JSON_SUFFIX
        return json.loads(self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read())

    def stored_at(self, function: AlphaVantageFunction) -> dict[str, datetime]:
        """When the stored reply of each company was written, by ticker."""

        folder = self._folder(function)
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=folder
        )
        return {
            stored["Key"].removeprefix(folder).removesuffix(JSON_SUFFIX): stored["LastModified"]
            for page in pages
            for stored in page.get("Contents", [])
            if stored["Key"].endswith(JSON_SUFFIX)
        }

    def _folder(self, function: AlphaVantageFunction) -> str:
        return f"{self._prefix}/{function.value}/"


class S3Archive:
    """Keeps the files of one table in S3."""

    def __init__(self, bucket: str, prefix: str, table: str, client: S3Client) -> None:
        self._bucket = bucket
        self._folder = f"{prefix}/{table}"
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
