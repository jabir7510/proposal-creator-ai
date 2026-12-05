"""Idempotent local Garage setup: layout, application key, private buckets and upload CORS."""

import time
from typing import Any

import boto3
import httpx
from botocore.config import Config

from app.core.config import Settings, get_settings


def _call(client: httpx.Client, method: str, path: str, **kwargs: Any) -> Any:
    response = client.request(method, f"/v2/{path}", **kwargs)
    response.raise_for_status()
    return response.json() if response.content else None


def _wait_for_admin(client: httpx.Client) -> dict[str, Any]:
    for _ in range(60):
        try:
            status: dict[str, Any] = _call(client, "GET", "GetClusterStatus")
            return status
        except httpx.HTTPError:
            time.sleep(1)
    raise RuntimeError("Garage admin API did not become available")


def bootstrap(settings: Settings) -> None:
    access_key = settings.app_object_storage_access_key.get_secret_value()
    secret_key = settings.app_object_storage_secret_key.get_secret_value()
    token = settings.garage_admin_token.get_secret_value()
    if not (access_key and secret_key and token):
        raise RuntimeError("Object storage keys and GARAGE_ADMIN_TOKEN must be set")
    buckets = (
        settings.app_object_storage_upload_bucket,
        settings.app_object_storage_artifact_bucket,
    )

    with httpx.Client(
        base_url=settings.garage_admin_endpoint,
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
    ) as admin:
        status = _wait_for_admin(admin)
        if status["layoutVersion"] == 0:
            role = {
                "id": status["nodes"][0]["id"],
                "zone": "local",
                "capacity": 5 * 1024**3,
                "tags": [],
            }
            _call(admin, "POST", "UpdateClusterLayout", json={"roles": [role]})
            _call(admin, "POST", "ApplyClusterLayout", json={"version": 1})
        keys = _call(admin, "GET", "ListKeys")
        if not any(k["id"] == access_key for k in keys):
            body = {
                "accessKeyId": access_key,
                "secretAccessKey": secret_key,
                "name": "proposal-app",
            }
            _call(admin, "POST", "ImportKey", json=body)
        existing = {
            alias: b["id"]
            for b in _call(admin, "GET", "ListBuckets")
            for alias in b["globalAliases"]
        }
        for name in buckets:
            bucket_id = existing.get(name)
            if bucket_id is None:
                bucket_id = _call(admin, "POST", "CreateBucket", json={"globalAlias": name})["id"]
            grant = {
                "bucketId": bucket_id,
                "accessKeyId": access_key,
                "permissions": {"read": True, "write": True, "owner": True},
            }
            _call(admin, "POST", "AllowBucketKey", json=grant)

    s3 = boto3.client(
        "s3",
        endpoint_url=settings.app_object_storage_endpoint,
        region_name=settings.app_object_storage_region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )
    cors_rule = {
        "AllowedOrigins": settings.cors_origin_list,
        "AllowedMethods": ["PUT", "GET", "HEAD"],
        "AllowedHeaders": ["*"],
        "ExposeHeaders": ["ETag"],
        "MaxAgeSeconds": 600,
    }
    s3.put_bucket_cors(
        Bucket=settings.app_object_storage_upload_bucket,
        CORSConfiguration={"CORSRules": [cors_rule]},  # type: ignore[list-item]
    )


if __name__ == "__main__":
    bootstrap(get_settings())
    print("Garage is ready")
