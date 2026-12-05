"""
Factory helper to instantiate the configured StorageBackend from environment variables.
"""

from __future__ import annotations

from pathlib import Path

from .base import StorageBackend
from .config import StorageConfig
from .local import LocalStorageBackend
from .s3 import S3StorageBackend


def get_storage_backend(
    config: StorageConfig | None = None,
    default_data_root: str | Path | None = None,
) -> StorageBackend:
    cfg = config or StorageConfig.from_env(default_data_root=default_data_root)
    if cfg.backend == "s3":
        return S3StorageBackend(cfg)
    return LocalStorageBackend(data_root=cfg.data_root, url_prefix=cfg.local_url_prefix)
