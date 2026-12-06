"""
Local filesystem storage backend with atomic writes (.tmp.{pid} -> os.replace).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from .base import StorageBackend, StorageScope, normalize_key


class LocalStorageBackend(StorageBackend):
    def __init__(self, data_root: str | Path, url_prefix: str = "/storage"):
        self.data_root = Path(data_root).resolve()
        self.raw_root = self.data_root / "raw"
        self.public_root = self.data_root / "public"
        self.private_root = self.data_root / "private"
        self.url_prefix = url_prefix.rstrip("/") or "/storage"

        self.raw_root.mkdir(parents=True, exist_ok=True)
        self.public_root.mkdir(parents=True, exist_ok=True)
        self.private_root.mkdir(parents=True, exist_ok=True)

    @property
    def backend_name(self) -> str:
        return "local"

    def _resolve_path(self, scope: StorageScope, key: str) -> Path:
        clean_key = normalize_key(key)
        if scope == "raw":
            base = self.raw_root
        elif scope == "public":
            base = self.public_root
        elif scope == "private":
            base = self.private_root
        else:
            raise ValueError(f"Unsupported storage scope: {scope!r}")
        return base / clean_key

    def public_url(self, key: str) -> str:
        clean_key = normalize_key(key)
        return f"{self.url_prefix}/{clean_key}"

    def put_bytes(
        self,
        scope: StorageScope,
        key: str,
        data: bytes,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        target_path = self._resolve_path(scope, key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.tmp.{os.getpid()}")
        try:
            with open(tmp_path, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        return self.public_url(key) if scope == "public" else str(target_path)

    def get_bytes(self, scope: StorageScope, key: str) -> bytes | None:
        target_path = self._resolve_path(scope, key)
        if not target_path.exists():
            return None
        return target_path.read_bytes()

    def exists(self, scope: StorageScope, key: str) -> bool:
        return self._resolve_path(scope, key).exists()

    def delete(self, scope: StorageScope, key: str) -> None:
        target_path = self._resolve_path(scope, key)
        try:
            target_path.unlink()
        except FileNotFoundError:
            pass

    def download_to_file(self, scope: StorageScope, key: str, dest_path: str | Path) -> bool:
        src_path = self._resolve_path(scope, key)
        if not src_path.exists():
            return False
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, dest)
        return True

    def upload_file(
        self,
        scope: StorageScope,
        key: str,
        src_path: str | Path,
        content_type: str | None = None,
        cache_control: str | None = None,
    ) -> str:
        target_path = self._resolve_path(scope, key)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{target_path.name}.tmp.{os.getpid()}")
        try:
            shutil.copy2(src_path, tmp_path)
            os.replace(tmp_path, target_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
        return self.public_url(key) if scope == "public" else str(target_path)
