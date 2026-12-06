"""
Abstract interface for Starlight Stay storage backends (local filesystem & S3/MinIO/R2).
"""

from __future__ import annotations

import json
import mimetypes
import os
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Literal

StorageScope = Literal["raw", "public", "private"]

CACHE_CONTROL_IMMUTABLE = os.getenv("STORAGE_CACHE_CONTROL_IMMUTABLE", "public, max-age=31536000, immutable")
CACHE_CONTROL_MUTABLE = os.getenv("STORAGE_CACHE_CONTROL_MUTABLE", "public, max-age=60")


def normalize_key(key: str) -> str:
    """Normalize an object key to POSIX-style relative path without leading slash."""
    cleaned = key.replace("\\", "/").strip().lstrip("/")
    if not cleaned or ".." in cleaned.split("/"):
        raise ValueError(f"Invalid storage key: {key!r}")
    return cleaned


def guess_content_type(key: str, default: str = "application/octet-stream") -> str:
    content_type, _ = mimetypes.guess_type(key)
    return content_type or default


class StorageBackend(ABC):
    """Unified interface for reading and writing raw/public assets."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """Identifier of the backend ('local' or 's3')."""

    @abstractmethod
    def public_url(self, key: str) -> str:
        """Return the serving URL/path for a key in the public scope."""

    @abstractmethod
    def put_bytes(
        self,
        scope: StorageScope,
        key: str,
        data: bytes,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        """Store raw bytes and return the public URL (for public scope) or storage URI."""

    @abstractmethod
    def get_bytes(self, scope: StorageScope, key: str) -> bytes | None:
        """Read bytes for key, or return None if the object does not exist."""

    @abstractmethod
    def exists(self, scope: StorageScope, key: str) -> bool:
        """Return True if the object exists."""

    @abstractmethod
    def delete(self, scope: StorageScope, key: str) -> None:
        """Delete an object if it exists (idempotent)."""

    def download_to_file(self, scope: StorageScope, key: str, dest_path: str | Path) -> bool:
        """
        Stream an object directly to a local file path (for large files like H5/rasters).
        Returns True if downloaded, False if the object does not exist.
        """
        data = self.get_bytes(scope, key)
        if data is None:
            return False
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return True

    def upload_file(
        self,
        scope: StorageScope,
        key: str,
        src_path: str | Path,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        """Stream a local file to storage (for large files like H5/rasters)."""
        data = Path(src_path).read_bytes()
        return self.put_bytes(
            scope=scope,
            key=key,
            data=data,
            content_type=content_type,
            cache_control=cache_control,
        )

    def put_json(
        self,
        scope: StorageScope,
        key: str,
        payload: Any,
        cache_control: str | None = CACHE_CONTROL_MUTABLE,
    ) -> str:
        encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return self.put_bytes(
            scope=scope,
            key=key,
            data=encoded,
            content_type="application/json; charset=utf-8",
            cache_control=cache_control,
        )

    def get_json(self, scope: StorageScope, key: str) -> Any | None:
        raw = self.get_bytes(scope, key)
        if raw is None:
            return None
        return json.loads(raw.decode("utf-8"))
