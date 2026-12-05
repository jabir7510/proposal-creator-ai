"""S3-compatible object storage (Garage locally; MinIO/AWS also work). boto3 is synchronous, so
every call runs in a worker thread. Presigned URLs use the browser-facing endpoint."""

import asyncio
import hashlib
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings

UPLOAD_URL_SECONDS = 600
DOWNLOAD_URL_SECONDS = 300
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename(name: str, max_length: int = 120) -> str:
    """Server-generated object names: no path separators, traversal or control characters."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "file"
    return cleaned[-max_length:]


class Keys:
    """Object key layout (spec 4.2). Every key is scoped by workspace and prospect."""

    @staticmethod
    def _prospect(workspace_id: uuid.UUID, prospect_id: uuid.UUID) -> str:
        return f"workspaces/{workspace_id}/prospects/{prospect_id}"

    @classmethod
    def upload(cls, ws: uuid.UUID, p: uuid.UUID, document_id: uuid.UUID, filename: str) -> str:
        return f"{cls._prospect(ws, p)}/uploads/{document_id}/{safe_filename(filename)}"

    @classmethod
    def extracted(cls, ws: uuid.UUID, p: uuid.UUID, document_id: uuid.UUID, revision: int) -> str:
        return f"{cls._prospect(ws, p)}/extracted/{document_id}/{revision}/content.json"

    @classmethod
    def crawl_page(
        cls, ws: uuid.UUID, p: uuid.UUID, crawl_job_id: uuid.UUID, page_id: uuid.UUID
    ) -> str:
        return f"{cls._prospect(ws, p)}/crawl/{crawl_job_id}/{page_id}.json"

    @classmethod
    def proposal(
        cls, ws: uuid.UUID, p: uuid.UUID, proposal_id: uuid.UUID, revision: int, name: str
    ) -> str:
        return f"{cls._prospect(ws, p)}/proposals/{proposal_id}/r{revision}/{safe_filename(name)}"

    @staticmethod
    def catalog(ws: uuid.UUID, source_id: uuid.UUID, revision: int) -> str:
        return f"workspaces/{ws}/catalog/{source_id}/{revision}/content.json"

    @classmethod
    def prospect_prefix(cls, ws: uuid.UUID, p: uuid.UUID) -> str:
        return cls._prospect(ws, p) + "/"


@dataclass(frozen=True)
class ObjectInfo:
    size: int
    content_type: str | None
    metadata: dict[str, str]


class ObjectStorage:
    def __init__(self, settings: Settings) -> None:
        common: dict[str, Any] = {
            "region_name": settings.app_object_storage_region,
            "aws_access_key_id": settings.app_object_storage_access_key.get_secret_value(),
            "aws_secret_access_key": settings.app_object_storage_secret_key.get_secret_value(),
            "config": Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        }
        self._client = boto3.client(
            "s3", endpoint_url=settings.app_object_storage_endpoint, **common
        )
        self._presigner = boto3.client(
            "s3", endpoint_url=settings.app_object_storage_public_endpoint, **common
        )
        self.uploads = settings.app_object_storage_upload_bucket
        self.artifacts = settings.app_object_storage_artifact_bucket

    async def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        content_type: str,
        metadata: dict[str, str] | None = None,
    ) -> str:
        """Returns the SHA-256 of the stored bytes."""
        digest = hashlib.sha256(data).hexdigest()
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata={"sha256": digest, **(metadata or {})},
        )
        return digest

    async def get_bytes(self, bucket: str, key: str, max_bytes: int | None = None) -> bytes:
        def read() -> bytes:
            response = self._client.get_object(Bucket=bucket, Key=key)
            body = response["Body"]
            if max_bytes is not None and response["ContentLength"] > max_bytes:
                body.close()
                raise ValueError("object exceeds the allowed size")
            data: bytes = body.read()
            return data

        return await asyncio.to_thread(read)

    async def head(self, bucket: str, key: str) -> ObjectInfo | None:
        def run() -> ObjectInfo | None:
            try:
                r = self._client.head_object(Bucket=bucket, Key=key)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                    return None
                raise
            return ObjectInfo(r["ContentLength"], r.get("ContentType"), r.get("Metadata", {}))

        return await asyncio.to_thread(run)

    async def delete(self, bucket: str, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=bucket, Key=key)

    async def delete_prefix(self, bucket: str, prefix: str) -> int:
        if not prefix.startswith("workspaces/") or prefix.count("/") < 3:
            raise ValueError("refusing to delete an unscoped prefix")
        return await self._delete_prefix(bucket, prefix)

    async def _delete_prefix(self, bucket: str, prefix: str) -> int:

        def run() -> int:
            deleted = 0
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
                objects = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                if objects:
                    self._client.delete_objects(Bucket=bucket, Delete={"Objects": objects})  # type: ignore[typeddict-item]
                    deleted += len(objects)
            return deleted

        return await asyncio.to_thread(run)

    async def delete_workspace_objects(self, bucket: str, workspace_id: uuid.UUID) -> int:
        """Deletes every object of one workspace (demo reset); the prefix is built from the UUID."""
        if not isinstance(workspace_id, uuid.UUID):
            raise ValueError("workspace_id is required")
        return await self._delete_prefix(bucket, f"workspaces/{workspace_id}/")

    async def presign_put(self, bucket: str, key: str, content_type: str) -> str:
        url: str = await asyncio.to_thread(
            self._presigner.generate_presigned_url,
            "put_object",
            Params={"Bucket": bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=UPLOAD_URL_SECONDS,
        )
        return url

    async def presign_get(self, bucket: str, key: str, download_name: str | None = None) -> str:
        params: dict[str, str] = {"Bucket": bucket, "Key": key}
        if download_name:
            params["ResponseContentDisposition"] = (
                f'attachment; filename="{safe_filename(download_name)}"'
            )
        url: str = await asyncio.to_thread(
            self._presigner.generate_presigned_url,
            "get_object",
            Params=params,
            ExpiresIn=DOWNLOAD_URL_SECONDS,
        )
        return url


@lru_cache
def get_storage() -> ObjectStorage:
    return ObjectStorage(get_settings())
