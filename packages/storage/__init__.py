"""
Shared storage abstraction package for Starlight Stay.
Supports local filesystem ('local') and S3-compatible object storage ('s3': MinIO / Cloudflare R2).
"""

from .base import (
    CACHE_CONTROL_IMMUTABLE,
    CACHE_CONTROL_MUTABLE,
    StorageBackend,
    StorageScope,
    guess_content_type,
    normalize_key,
)
from .config import StorageConfig
from .factory import get_storage_backend
from .local import LocalStorageBackend
from .s3 import S3StorageBackend

__all__ = [
    "CACHE_CONTROL_IMMUTABLE",
    "CACHE_CONTROL_MUTABLE",
    "LocalStorageBackend",
    "S3StorageBackend",
    "StorageBackend",
    "StorageConfig",
    "StorageScope",
    "get_storage_backend",
    "guess_content_type",
    "normalize_key",
]
