"""Storage adapters for ingestion outputs."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Protocol

import boto3


class S3Client(Protocol):
    """S3 client surface needed by the writer."""

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str,
    ) -> object: ...


class S3JsonWriter:
    """Write JSON payloads to S3 using stable object keys."""

    def __init__(
        self,
        bucket: str,
        prefix: str,
        *,
        region: str,
        client: S3Client | None = None,
    ) -> None:
        if not bucket.strip():
            raise ValueError("bucket must be non-empty.")

        self._bucket = bucket.strip()
        self._prefix = prefix.strip("/")
        self._client: S3Client = client or boto3.session.Session(region_name=region).client("s3")

    def write_json(self, key_parts: tuple[str, ...], payload: Mapping[str, Any]) -> str:
        """Write a JSON payload and return the S3 object key."""

        key = self._build_key(key_parts)
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=body,
            ContentType="application/json",
        )
        return key

    def _build_key(self, key_parts: tuple[str, ...]) -> str:
        clean_parts = tuple(part.strip("/") for part in key_parts if part.strip("/"))
        if not clean_parts:
            raise ValueError("key_parts must contain at least one non-empty part.")

        if self._prefix:
            return "/".join((self._prefix, *clean_parts))
        return "/".join(clean_parts)
