"""
Storage management module for satellite frames, manifests, and latest metadata.
All times are stored and represented in UTC ISO-8601 format (YYYY-MM-DDTHH:MM:SSZ).
Supports both local filesystem and S3-compatible object storage (MinIO / Cloudflare R2)
via packages.storage.StorageBackend.
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path
from datetime import datetime, timezone
from typing import Any
from PIL import Image

try:
    from storage import (
        CACHE_CONTROL_IMMUTABLE,
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from storage import (
        CACHE_CONTROL_IMMUTABLE,
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )

KO_BOUNDS = {
    "south": 28.0,
    "north": 44.0,
    "west": 120.0,
    "east": 134.0,
}


def format_utc_iso(dt: datetime) -> str:
    """Ensure datetime is in UTC and format as ISO 8601 string ending with 'Z'."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(dt_str: str) -> datetime:
    """Parse ISO 8601 string to UTC datetime."""
    clean_str = dt_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean_str)
    return dt.astimezone(timezone.utc)


def atomic_write_file(target_path: Path, write_fn: Any) -> None:
    """
    Atomically write to target_path by writing to a temporary file
    in the same directory and renaming it.
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = target_path.with_name(f".{target_path.name}.tmp.{os.getpid()}")
    try:
        write_fn(temp_file)
        os.replace(temp_file, target_path)
    except Exception:
        if temp_file.exists():
            try:
                temp_file.unlink()
            except OSError:
                pass
        raise


class SatelliteStorage:
    """
    Manages storage layout for satellite imagery across Local or S3 backends:
      raw scope:    <sub_namespace>/YYYY/MM/DD/HHMM.png
      public scope: <sub_namespace>/frames/YYYY/MM/DD/HHMM.png
                    <sub_namespace>/manifests/YYYY/MM/DD.json
                    <sub_namespace>/latest_meta.json
    Supports subdirectory prefix for testing: e.g. 'test/satellite' vs 'satellite'.
    """

    def __init__(
        self,
        data_root: str | Path | None = None,
        url_prefix: str = "/storage",
        backend: StorageBackend | None = None,
    ):
        if backend is not None:
            self.backend = backend
        elif data_root is not None:
            self.backend = LocalStorageBackend(data_root=data_root, url_prefix=url_prefix)
        else:
            self.backend = get_storage_backend()

        self.url_prefix = url_prefix.rstrip("/")
        if isinstance(self.backend, LocalStorageBackend):
            self.data_root: Path | None = self.backend.data_root
            self.raw_root: Path | None = self.backend.raw_root
            self.public_root: Path | None = self.backend.public_root
        else:
            self.data_root = None
            self.raw_root = None
            self.public_root = None

    @classmethod
    def from_env(cls, default_data_root: str | Path | None = None) -> "SatelliteStorage":
        backend = get_storage_backend(default_data_root=default_data_root)
        return cls(backend=backend)

    def get_frame_subpath(self, observed_at: datetime) -> str:
        """
        Returns 'YYYY/MM/DD/HHMM.png' based on UTC observation time.
        """
        dt_utc = observed_at.astimezone(timezone.utc) if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
        return f"{dt_utc.strftime('%Y/%m/%d')}/{dt_utc.strftime('%H%M')}.png"

    def get_manifest_subpath(self, observed_at: datetime) -> str:
        """
        Returns 'YYYY/MM/DD.json' based on UTC observation date.
        """
        dt_utc = observed_at.astimezone(timezone.utc) if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
        return f"{dt_utc.strftime('%Y/%m/%d')}.json"

    def _public_ref(self, key: str) -> str:
        if isinstance(self.backend, LocalStorageBackend):
            return str(self.backend.public_root / key)
        return self.backend.public_url(key)

    def save_raw_frame(
        self,
        raw_bytes: bytes,
        observed_at: datetime,
        sub_namespace: str = "satellite",
    ) -> Path | str:
        """
        Saves raw unrefined image to raw/<sub_namespace>/YYYY/MM/DD/HHMM.png.
        """
        subpath = self.get_frame_subpath(observed_at)
        raw_key = f"{sub_namespace.strip('/')}/{subpath}"
        stored = self.backend.put_bytes(
            scope="raw",
            key=raw_key,
            data=raw_bytes,
            content_type="image/png",
        )
        if isinstance(self.backend, LocalStorageBackend):
            return Path(stored)
        return stored

    def save_public_frame(
        self,
        img: Image.Image,
        observed_at: datetime,
        sub_namespace: str = "satellite",
        bounds: dict | None = None,
        is_mock: bool = False,
    ) -> dict[str, Any]:
        """
        1. Saves processed frame image to public/<sub_namespace>/frames/YYYY/MM/DD/HHMM.png
        2. Updates day manifest at public/<sub_namespace>/manifests/YYYY/MM/DD.json
        3. Updates latest metadata at public/<sub_namespace>/latest_meta.json
           (Guarantees latest pointer does not regress if an older frame is backfilled)
        """
        if bounds is None:
            bounds = KO_BOUNDS

        ns = sub_namespace.strip("/")
        obs_iso = format_utc_iso(observed_at)
        frame_rel = self.get_frame_subpath(observed_at)
        frame_key = f"{ns}/frames/{frame_rel}"

        # 1. Encode PNG in memory and store with immutable cache headers
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        url_image_path = self.backend.put_bytes(
            scope="public",
            key=frame_key,
            data=buf.getvalue(),
            content_type="image/png",
            cache_control=CACHE_CONTROL_IMMUTABLE,
        )

        # 2. Update day manifest
        manifest_rel = self.get_manifest_subpath(observed_at)
        manifest_key = f"{ns}/manifests/{manifest_rel}"
        self._update_manifest(
            manifest_key=manifest_key,
            observed_at_iso=obs_iso,
            image_url_path=url_image_path,
            bounds=bounds,
            is_mock=is_mock,
        )

        # 3. Update latest_meta.json (with monotonicity / pointer protection)
        latest_meta_key = f"{ns}/latest_meta.json"
        meta_result = self._update_latest_meta(
            latest_meta_key=latest_meta_key,
            observed_at_iso=obs_iso,
            image_url_path=url_image_path,
            bounds=bounds,
            is_mock=is_mock,
        )

        return {
            "observedAt": obs_iso,
            "imagePath": url_image_path,
            "filePath": self._public_ref(frame_key),
            "manifestPath": self._public_ref(manifest_key),
            "latestMetaPath": self._public_ref(latest_meta_key),
            "isLatest": meta_result.get("isLatest", True),
        }

    def _update_manifest(
        self,
        manifest_key: str,
        observed_at_iso: str,
        image_url_path: str,
        bounds: dict,
        is_mock: bool,
    ) -> None:
        """
        Updates day manifest, ensuring deduplication by observedAt and ascending sort.
        """
        frames: list[dict[str, Any]] = []
        try:
            data = self.backend.get_json("public", manifest_key)
            if isinstance(data, dict) and "frames" in data:
                frames = data["frames"]
            elif isinstance(data, list):
                frames = data
        except Exception:
            frames = []

        # Deduplicate by observedAt: replace if existing, otherwise append
        frame_map = {item["observedAt"]: item for item in frames if "observedAt" in item}
        frame_map[observed_at_iso] = {
            "observedAt": observed_at_iso,
            "imagePath": image_url_path,
            "bounds": bounds,
            "isMock": is_mock,
        }

        # Sort chronologically by observedAt ascending
        sorted_frames = sorted(frame_map.values(), key=lambda x: x["observedAt"])
        date_str = observed_at_iso.split("T")[0]

        manifest_data = {
            "date": date_str,
            "updatedAt": format_utc_iso(datetime.now(timezone.utc)),
            "count": len(sorted_frames),
            "frames": sorted_frames,
        }

        self.backend.put_json(
            scope="public",
            key=manifest_key,
            payload=manifest_data,
            cache_control=CACHE_CONTROL_MUTABLE,
        )

    def _update_latest_meta(
        self,
        latest_meta_key: str,
        observed_at_iso: str,
        image_url_path: str,
        bounds: dict,
        is_mock: bool,
    ) -> dict[str, Any]:
        """
        Updates latest_meta.json ONLY IF observed_at_iso is >= current pointer.
        Prevents pointer regression when past frames are processed out-of-order.
        """
        new_obs_dt = parse_utc_iso(observed_at_iso)
        current_meta = None

        try:
            current_meta = self.backend.get_json("public", latest_meta_key)
        except Exception:
            current_meta = None

        if current_meta and "observedAt" in current_meta:
            try:
                curr_obs_dt = parse_utc_iso(current_meta["observedAt"])
                if new_obs_dt < curr_obs_dt:
                    # New frame is older than current latest pointer; keep existing pointer!
                    return {"isLatest": False, "meta": current_meta}
            except Exception:
                pass

        new_meta = {
            "observedAt": observed_at_iso,
            "imagePath": image_url_path,
            "bounds": bounds,
            "isMock": is_mock,
            "updatedAt": format_utc_iso(datetime.now(timezone.utc)),
        }

        self.backend.put_json(
            scope="public",
            key=latest_meta_key,
            payload=new_meta,
            cache_control=CACHE_CONTROL_MUTABLE,
        )
        return {"isLatest": True, "meta": new_meta}
