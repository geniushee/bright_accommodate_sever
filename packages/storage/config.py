"""
Storage backend configuration loaded from environment variables.
Supports switching between local filesystem ('local') and S3-compatible
object storage ('s3': MinIO for local dev, Cloudflare R2 / AWS S3 for production).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StorageConfig:
    backend: str = "local"  # "local" | "s3"
    data_root: Path = Path("local_storage")
    local_url_prefix: str = "/storage"

    # S3-compatible settings (MinIO / Cloudflare R2 / AWS S3)
    s3_endpoint_url: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_raw_bucket: str = "starlight-raw"
    s3_public_bucket: str = "starlight-public"
    s3_private_bucket: str = "starlight-private"
    s3_public_base_url: str = ""
    s3_addressing_style: str = "path"  # "path" (MinIO/R2 safe) | "virtual" | "auto"

    @classmethod
    def from_env(cls, default_data_root: str | Path | None = None) -> "StorageConfig":
        backend = os.getenv("STORAGE_BACKEND", "local").strip().lower()
        if backend not in ("local", "s3"):
            raise ValueError(f"Unsupported STORAGE_BACKEND: {backend!r} (expected 'local' or 's3')")

        if default_data_root is None:
            default_data_root = Path(__file__).resolve().parent.parent.parent / "local_storage"
        data_root = Path(os.getenv("DATA_ROOT", str(default_data_root))).resolve()

        endpoint = os.getenv("S3_ENDPOINT_URL", "").strip() or None
        public_bucket = os.getenv("S3_PUBLIC_BUCKET", "starlight-public").strip()
        public_base_url = os.getenv("S3_PUBLIC_BASE_URL", "").strip().rstrip("/")
        if not public_base_url and endpoint:
            public_base_url = f"{endpoint.rstrip('/')}/{public_bucket}"

        return cls(
            backend=backend,
            data_root=data_root,
            local_url_prefix=os.getenv("LOCAL_STORAGE_URL_PREFIX", "/storage").rstrip("/") or "/storage",
            s3_endpoint_url=endpoint,
            s3_region=os.getenv("S3_REGION", "us-east-1").strip() or "us-east-1",
            s3_access_key_id=os.getenv("S3_ACCESS_KEY_ID", "").strip(),
            s3_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY", "").strip(),
            s3_raw_bucket=os.getenv("S3_RAW_BUCKET", "starlight-raw").strip(),
            s3_public_bucket=public_bucket,
            s3_private_bucket=os.getenv("S3_PRIVATE_BUCKET", "starlight-private").strip(),
            s3_public_base_url=public_base_url,
            s3_addressing_style=os.getenv("S3_ADDRESSING_STYLE", "path").strip().lower() or "path",
        )
