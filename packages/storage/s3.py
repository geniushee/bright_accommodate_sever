"""
S3-compatible object storage backend powered by boto3.
Works identically with MinIO (local dev), Cloudflare R2 (production), and AWS S3.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from .base import (
    StorageBackend,
    StorageScope,
    guess_content_type,
    normalize_key,
)
from .config import StorageConfig


def _build_boto_config(addressing_style: str) -> Any:
    from botocore.config import Config

    kwargs: dict[str, Any] = {
        "signature_version": "s3v4",
        "s3": {"addressing_style": addressing_style},
        "retries": {"max_attempts": 3, "mode": "standard"},
    }
    # boto3/botocore >= 1.36 enables CRC32 checksums by default, which can fail on
    # S3-compatible providers like Cloudflare R2 or older MinIO versions unless set
    # to 'when_required'.
    sig = inspect.signature(Config.__init__)
    if "request_checksum_calculation" in sig.parameters:
        kwargs["request_checksum_calculation"] = "when_required"
    if "response_checksum_validation" in sig.parameters:
        kwargs["response_checksum_validation"] = "when_required"

    return Config(**kwargs)


def _is_not_found_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return code in ("NoSuchKey", "404", "NotFound") or status == 404


class S3StorageBackend(StorageBackend):
    def __init__(self, config: StorageConfig, client: Any | None = None):
        self.config = config
        self.raw_bucket = config.s3_raw_bucket
        self.public_bucket = config.s3_public_bucket
        self.private_bucket = config.s3_private_bucket
        self.public_base_url = config.s3_public_base_url.rstrip("/")

        if client is not None:
            self._client = client
        else:
            import boto3

            self._client = boto3.client(
                "s3",
                endpoint_url=config.s3_endpoint_url,
                region_name=config.s3_region,
                aws_access_key_id=config.s3_access_key_id or None,
                aws_secret_access_key=config.s3_secret_access_key or None,
                config=_build_boto_config(config.s3_addressing_style),
            )

    @property
    def backend_name(self) -> str:
        return "s3"

    def _bucket_for(self, scope: StorageScope) -> str:
        if scope == "raw":
            return self.raw_bucket
        if scope == "public":
            return self.public_bucket
        if scope == "private":
            return self.private_bucket
        raise ValueError(f"Unsupported storage scope: {scope!r}")

    def public_url(self, key: str) -> str:
        clean_key = normalize_key(key)
        if self.public_base_url:
            return f"{self.public_base_url}/{clean_key}"
        return f"s3://{self.public_bucket}/{clean_key}"

    def put_bytes(
        self,
        scope: StorageScope,
        key: str,
        data: bytes,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        put_kwargs: dict[str, Any] = {
            "Bucket": bucket,
            "Key": clean_key,
            "Body": data,
            "ContentType": content_type or guess_content_type(clean_key),
        }
        if cache_control:
            put_kwargs["CacheControl"] = cache_control

        self._client.put_object(**put_kwargs)
        return self.public_url(clean_key) if scope == "public" else f"s3://{bucket}/{clean_key}"

    def get_bytes(self, scope: StorageScope, key: str) -> bytes | None:
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        try:
            resp = self._client.get_object(Bucket=bucket, Key=clean_key)
            return resp["Body"].read()
        except Exception as exc:
            if _is_not_found_error(exc):
                return None
            raise

    def exists(self, scope: StorageScope, key: str) -> bool:
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        try:
            self._client.head_object(Bucket=bucket, Key=clean_key)
            return True
        except Exception as exc:
            if _is_not_found_error(exc):
                return False
            raise

    def delete(self, scope: StorageScope, key: str) -> None:
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        try:
            self._client.delete_object(Bucket=bucket, Key=clean_key)
        except Exception as exc:
            if _is_not_found_error(exc):
                return
            raise

    def download_to_file(self, scope: StorageScope, key: str, dest_path: str | Path) -> bool:
        """Stream an S3 object directly to disk via boto3 download_file (avoids full-file RAM buffering)."""
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)

        if hasattr(self._client, "download_file"):
            try:
                self._client.download_file(bucket, clean_key, str(dest))
                return True
            except Exception as exc:
                if _is_not_found_error(exc):
                    if dest.exists():
                        try:
                            dest.unlink()
                        except OSError:
                            pass
                    return False
                raise

        return super().download_to_file(scope, key, dest)

    def upload_file(
        self,
        scope: StorageScope,
        key: str,
        src_path: str | Path,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        """Stream a local file directly to S3 via boto3 upload_file."""
        clean_key = normalize_key(key)
        bucket = self._bucket_for(scope)
        extra_args: dict[str, str] = {
            "ContentType": content_type or guess_content_type(clean_key),
        }
        if cache_control:
            extra_args["CacheControl"] = cache_control

        if hasattr(self._client, "upload_file"):
            self._client.upload_file(str(src_path), bucket, clean_key, ExtraArgs=extra_args)
            return self.public_url(clean_key) if scope == "public" else f"s3://{bucket}/{clean_key}"

        return super().upload_file(
            scope=scope,
            key=key,
            src_path=src_path,
            content_type=content_type,
            cache_control=cache_control,
        )
