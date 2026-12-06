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
    Manages storage layout for cloud/satellite imagery across Local or S3 backends:
      raw scope:    <sub_namespace>/YYYYMMDD/HHMM.png
      public scope: <sub_namespace>/YYYYMMDD/HHMM.png (or HHMM_tile_xxx_yyy.png for tiled frames)
                    <sub_namespace>/manifests/YYYYMMDD.json
                    <sub_namespace>/latest_meta.json
    Supports subdirectory prefix for testing: e.g. 'test/cloud' vs 'cloud'.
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
            self.private_root: Path | None = self.backend.private_root
        else:
            self.data_root = None
            self.raw_root = None
            self.public_root = None
            self.private_root = None

    @classmethod
    def from_env(cls, default_data_root: str | Path | None = None) -> "SatelliteStorage":
        backend = get_storage_backend(default_data_root=default_data_root)
        return cls(backend=backend)

    def get_frame_subpath(
        self,
        observed_at: datetime,
        tile_x: str | int | None = None,
        tile_y: str | int | None = None,
    ) -> str:
        """
        Returns 'YYYYMMDD/HHMM.png' (or 'YYYYMMDD/HHMM_tile_{x}_{y}.png' when tiled)
        based on UTC observation time (24-hour HHMM).
        """
        dt_utc = observed_at.astimezone(timezone.utc) if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
        date_dir = dt_utc.strftime("%Y%m%d")
        hhmi24 = dt_utc.strftime("%H%M")
        if tile_x is not None and tile_y is not None:
            return f"{date_dir}/{hhmi24}_tile_{tile_x}_{tile_y}.png"
        return f"{date_dir}/{hhmi24}.png"

    def get_manifest_subpath(self, observed_at: datetime) -> str:
        """
        Returns 'YYYYMMDD.json' based on UTC observation date.
        """
        dt_utc = observed_at.astimezone(timezone.utc) if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
        return f"{dt_utc.strftime('%Y%m%d')}.json"

    def _public_ref(self, key: str) -> str:
        if isinstance(self.backend, LocalStorageBackend):
            return str(self.backend.public_root / key)
        return self.backend.public_url(key)

    def get_raw_frame_key(
        self,
        observed_at: datetime,
        sub_namespace: str = "cloud",
    ) -> str:
        """Return object key 'raw/<sub_namespace>/YYYYMMDD/HHMM.png' (relative to raw scope)."""
        subpath = self.get_frame_subpath(observed_at)
        return f"{sub_namespace.strip('/')}/{subpath}"

    def raw_frame_exists(
        self,
        observed_at: datetime,
        sub_namespace: str = "cloud",
    ) -> bool:
        return self.backend.exists("raw", self.get_raw_frame_key(observed_at, sub_namespace=sub_namespace))

    def load_raw_frame(
        self,
        observed_at: datetime,
        sub_namespace: str = "cloud",
    ) -> bytes | None:
        return self.backend.get_bytes("raw", self.get_raw_frame_key(observed_at, sub_namespace=sub_namespace))

    def save_raw_frame(
        self,
        raw_bytes: bytes,
        observed_at: datetime,
        sub_namespace: str = "cloud",
    ) -> Path | str:
        """
        Saves raw unrefined image to raw/<sub_namespace>/YYYYMMDD/HHMM.png.
        """
        raw_key = self.get_raw_frame_key(observed_at, sub_namespace=sub_namespace)
        stored = self.backend.put_bytes(
            scope="raw",
            key=raw_key,
            data=raw_bytes,
            content_type="image/png",
        )
        if isinstance(self.backend, LocalStorageBackend):
            return Path(stored)
        return stored

    def save_public_tiled_frame(
        self,
        tile_result: dict[str, Any],
        observed_at: datetime,
        sub_namespace: str = "cloud",
        *,
        area: str = "ea",
        data_type: str = "ir105",
        raw_key: str | None = None,
        is_mock: bool = False,
    ) -> dict[str, Any]:
        """
        Publish a tiled satellite frame (e.g. 10°x10° East Asia Web Mercator tiles) to public storage:
          1. Uploads each non-empty tile PNG to public/<ns>/YYYYMMDD/HHMM_tile_{lat}_{lon}.png (immutable)
          2. Writes per-frame tiles manifest to public/<ns>/YYYYMMDD/HHMM_tiles_manifest.json
          3. Updates day manifest public/<ns>/manifests/YYYYMMDD.json
          4. Updates latest_meta.json public/<ns>/latest_meta.json (with monotonicity protection)
        """
        ns = sub_namespace.strip("/")
        obs_iso = format_utc_iso(observed_at)
        dt_utc = observed_at.astimezone(timezone.utc) if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
        date_dir = dt_utc.strftime("%Y%m%d")
        hhmm = dt_utc.strftime("%H%M")
        bounds = tile_result["bounds"]
        tile_size_deg = int(tile_result.get("tileSizeDeg", 10))
        tiles_manifest_map: dict[str, dict[str, Any]] = {}

        uploaded_count = 0
        skipped_empty = 0
        representative_url: str | None = None

        for tile in tile_result.get("tiles") or []:
            tile_key = str(tile["tileKey"])
            lat_min = int(tile["latMin"])
            lon_min = int(tile["lonMin"])
            tile_img = tile.get("image")

            if not tile.get("hasData") or tile_img is None:
                tiles_manifest_map[tile_key] = {
                    "hasData": False,
                    "bounds": tile["bounds"],
                    "cloudCoveragePct": tile.get("cloudCoveragePct", 0.0),
                }
                skipped_empty += 1
                continue

            tile_rel = self.get_frame_subpath(observed_at, tile_x=lat_min, tile_y=lon_min)
            tile_object_key = f"{ns}/{tile_rel}"
            buf = io.BytesIO()
            tile_img.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            tile_url = self.backend.put_bytes(
                scope="public",
                key=tile_object_key,
                data=png_bytes,
                content_type="image/png",
                cache_control=CACHE_CONTROL_IMMUTABLE,
            )

            tiles_manifest_map[tile_key] = {
                "hasData": True,
                "file": f"{hhmm}_tile_{lat_min}_{lon_min}.png",
                "url": tile_url,
                "bounds": tile["bounds"],
                "width": int(tile["width"]),
                "height": int(tile["height"]),
                "sizeKb": round(len(png_bytes) / 1024.0, 1),
                "cloudCoveragePct": tile.get("cloudCoveragePct", 0.0),
            }
            uploaded_count += 1
            if tile_key == "30_120" or representative_url is None:
                representative_url = tile_url

        updated_iso = format_utc_iso(datetime.now(timezone.utc))
        frame_tiles_manifest_key = f"{ns}/{date_dir}/{hhmm}_tiles_manifest.json"
        frame_tiles_manifest = {
            "observedAt": obs_iso,
            "area": area,
            "dataType": data_type,
            "projection": tile_result.get("projection"),
            "tileSizeDeg": tile_size_deg,
            "latMin": int(bounds["south"]),
            "latMax": int(bounds["north"]),
            "lonMin": int(bounds["west"]),
            "lonMax": int(bounds["east"]),
            "bounds": bounds,
            "cloudCoveragePct": tile_result.get("cloudCoveragePct", 0.0),
            "clearSkyRatio": tile_result.get("clearSkyRatio", 1.0),
            "rawKey": raw_key,
            "isMock": is_mock,
            "updatedAt": updated_iso,
            "tiles": tiles_manifest_map,
        }
        tiles_manifest_url = self.backend.put_json(
            scope="public",
            key=frame_tiles_manifest_key,
            payload=frame_tiles_manifest,
            cache_control=CACHE_CONTROL_MUTABLE,
        )

        # Update day manifest (backwards-compatible with single-image frames)
        manifest_rel = self.get_manifest_subpath(observed_at)
        manifest_key = f"{ns}/manifests/{manifest_rel}"
        extra_frame_fields = {
            "tiled": True,
            "area": area,
            "dataType": data_type,
            "tileSizeDeg": tile_size_deg,
            "tilesManifestPath": tiles_manifest_url,
            "tileCount": uploaded_count,
            "cloudCoveragePct": tile_result.get("cloudCoveragePct", 0.0),
        }
        self._update_manifest(
            manifest_key=manifest_key,
            observed_at_iso=obs_iso,
            image_url_path=representative_url or tiles_manifest_url,
            bounds=bounds,
            is_mock=is_mock,
            extra_fields=extra_frame_fields,
        )

        # Update latest_meta.json with monotonicity protection
        latest_meta_key = f"{ns}/latest_meta.json"
        extra_latest_fields = {
            **extra_frame_fields,
            "clearSkyRatio": tile_result.get("clearSkyRatio", 1.0),
            "rawKey": raw_key,
            "tiles": tiles_manifest_map,
        }
        meta_result = self._update_latest_meta(
            latest_meta_key=latest_meta_key,
            observed_at_iso=obs_iso,
            image_url_path=representative_url or tiles_manifest_url,
            bounds=bounds,
            is_mock=is_mock,
            extra_fields=extra_latest_fields,
        )

        from db.repository import sync_satellite_tiled_frame, try_sync_to_db

        db_sync = try_sync_to_db(
            sync_satellite_tiled_frame,
            frame_tiles_manifest,
            sub_namespace=ns,
        )

        return {
            "observedAt": obs_iso,
            "area": area,
            "dataType": data_type,
            "bounds": bounds,
            "tileSizeDeg": tile_size_deg,
            "uploadedTiles": uploaded_count,
            "skippedEmptyTiles": skipped_empty,
            "totalGridCells": len(tiles_manifest_map),
            "cloudCoveragePct": tile_result.get("cloudCoveragePct", 0.0),
            "clearSkyRatio": tile_result.get("clearSkyRatio", 1.0),
            "tilesManifestKey": frame_tiles_manifest_key,
            "tilesManifestPath": tiles_manifest_url,
            "manifestPath": self._public_ref(manifest_key),
            "latestMetaPath": self._public_ref(latest_meta_key),
            "isLatest": meta_result.get("isLatest", True),
            "dbSync": db_sync,
        }

    def save_public_frame(
        self,
        img: Image.Image,
        observed_at: datetime,
        sub_namespace: str = "cloud",
        bounds: dict | None = None,
        is_mock: bool = False,
        tile_x: str | int | None = None,
        tile_y: str | int | None = None,
    ) -> dict[str, Any]:
        """
        1. Saves processed frame image to public/<sub_namespace>/YYYYMMDD/HHMM.png
           (or YYYYMMDD/HHMM_tile_{x}_{y}.png when tile coordinates are supplied)
        2. Updates day manifest at public/<sub_namespace>/manifests/YYYYMMDD.json
        3. Updates latest metadata at public/<sub_namespace>/latest_meta.json
           (Guarantees latest pointer does not regress if an older frame is backfilled)
        """
        if bounds is None:
            bounds = KO_BOUNDS

        ns = sub_namespace.strip("/")
        obs_iso = format_utc_iso(observed_at)
        frame_rel = self.get_frame_subpath(observed_at, tile_x=tile_x, tile_y=tile_y)
        frame_key = f"{ns}/{frame_rel}"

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
        extra_fields: dict[str, Any] | None = None,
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
        entry: dict[str, Any] = {
            "observedAt": observed_at_iso,
            "imagePath": image_url_path,
            "bounds": bounds,
            "isMock": is_mock,
        }
        if extra_fields:
            entry.update(extra_fields)
        frame_map[observed_at_iso] = entry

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
        extra_fields: dict[str, Any] | None = None,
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

        new_meta: dict[str, Any] = {
            "observedAt": observed_at_iso,
            "imagePath": image_url_path,
            "bounds": bounds,
            "isMock": is_mock,
            "updatedAt": format_utc_iso(datetime.now(timezone.utc)),
        }
        if extra_fields:
            new_meta.update(extra_fields)

        self.backend.put_json(
            scope="public",
            key=latest_meta_key,
            payload=new_meta,
            cache_control=CACHE_CONTROL_MUTABLE,
        )
        return {"isLatest": True, "meta": new_meta}
