"""Object stores for decision-log segments: S3-compatible APIs or a local directory.

Credentials come from the standard AWS environment variables, shared config or an
instance role, never from the stateway configuration file. ``endpoint_url`` selects an
S3-compatible service other than AWS.
"""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import boto3
from botocore.exceptions import ClientError
from stateway_policy import FileObjectStore, ObjectStore

if TYPE_CHECKING:
    from types_boto3_s3 import S3Client
else:
    S3Client = object

__all__ = ["S3ObjectStore", "store_from_url"]


class S3ObjectStore:
    def __init__(self, bucket: str, client: S3Client) -> None:
        self._bucket = bucket
        self._client = client

    @classmethod
    def connect(
        cls, bucket: str, *, endpoint_url: str | None = None, region: str | None = None
    ) -> S3ObjectStore:
        client: S3Client = boto3.client("s3", endpoint_url=endpoint_url, region_name=region)
        return cls(bucket, client)

    async def put_new(self, key: str, data: bytes) -> bool:
        """A conditional PutObject (``If-None-Match: *``): the store refuses to replace an
        existing key. A store that ignores the condition would overwrite, so check that yours
        supports conditional writes."""

        def write() -> bool:
            try:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=data,
                    ContentType="application/x-ndjson",
                    IfNoneMatch="*",
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") in {"PreconditionFailed", "412"}:
                    return False
                raise
            return True

        return await asyncio.to_thread(write)

    async def get(self, key: str) -> bytes | None:
        def read() -> bytes | None:
            try:
                return self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                    return None
                raise

        return await asyncio.to_thread(read)

    async def list_keys(self, prefix: str) -> list[str]:
        def scan() -> list[str]:
            keys: list[str] = []
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix.rstrip("/") + "/"):
                keys.extend(item["Key"] for item in page.get("Contents", []) if "Key" in item)
            return sorted(keys)

        return await asyncio.to_thread(scan)


def store_from_url(
    url: str, *, endpoint_url: str | None = None, region: str | None = None
) -> tuple[ObjectStore, str]:
    """Return the store and key prefix for ``s3://bucket/prefix`` or ``file:///path``."""
    parsed = urlparse(url)
    if parsed.scheme == "s3" and parsed.netloc:
        prefix = parsed.path.strip("/") or "decisions"
        return S3ObjectStore.connect(
            parsed.netloc, endpoint_url=endpoint_url, region=region
        ), prefix
    if parsed.scheme == "file" and parsed.path:
        return FileObjectStore(Path(parsed.path)), "decisions"
    raise ValueError(f"Unsupported decision-log destination {url!r}; use s3:// or file://")
