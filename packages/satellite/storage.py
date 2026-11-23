"""
Storage management module for satellite frames, manifests, and latest metadata.
All times are stored and represented in UTC ISO-8601 format (YYYY-MM-DDTHH:MM:SSZ).
Implements atomic writes via temporary files and latest pointer protection.
"""

import os
import json
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from typing import Any
from PIL import Image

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
    Manages local storage layout for satellite imagery:
      raw_root: /data/raw
      public_root: /data/public
    Supports subdirectory prefix for testing: e.g. 'test/satellite' vs 'satellite'.
    """

    def __init__(self, data_root: str | Path, url_prefix: str = "/storage"):
        self.data_root = Path(data_root).resolve()
        self.raw_root = self.data_root / "raw"
        self.public_root = self.data_root / "public"
        self.url_prefix = url_prefix.rstrip("/")

        # Auto-create basic folders if needed
        self.raw_root.mkdir(parents=True, exist_ok=True)
        self.public_root.mkdir(parents=True, exist_ok=True)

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

    def save_raw_frame(
        self,
        raw_bytes: bytes,
        observed_at: datetime,
        sub_namespace: str = "satellite",
    ) -> Path:
        """
        Saves raw unrefined image to raw/<sub_namespace>/YYYY/MM/DD/HHMM.png.
        """
        subpath = self.get_frame_subpath(observed_at)
        target_path = self.raw_root / sub_namespace / subpath

        def write_bytes(tmp_path: Path):
            with open(tmp_path, "wb") as f:
                f.write(raw_bytes)
                f.flush()
                os.fsync(f.fileno())

        atomic_write_file(target_path, write_bytes)
        return target_path

    def save_public_frame(
        self,
        img: Image.Image,
        observed_at: datetime,
        sub_namespace: str = "satellite",
        bounds: dict | None = None,
        is_mock: bool = False,
    ) -> dict[str, Any]:
        """
        1. Atomically saves processed frame image to public/<sub_namespace>/frames/YYYY/MM/DD/HHMM.png
        2. Atomically updates day manifest at public/<sub_namespace>/manifests/YYYY/MM/DD.json
        3. Atomically updates latest metadata at public/<sub_namespace>/latest_meta.json
           (Guarantees latest pointer does not regress if an older frame is backfilled)
        """
        if bounds is None:
            bounds = KO_BOUNDS

        obs_iso = format_utc_iso(observed_at)
        frame_rel = self.get_frame_subpath(observed_at)
        frame_file_path = self.public_root / sub_namespace / "frames" / frame_rel
        url_image_path = f"{self.url_prefix}/{sub_namespace}/frames/{frame_rel}".replace("\\", "/")

        # 1. Save PNG frame atomically
        def write_png(tmp_path: Path):
            img.save(tmp_path, format="PNG", optimize=True)

        atomic_write_file(frame_file_path, write_png)

        # 2. Update day manifest
        manifest_rel = self.get_manifest_subpath(observed_at)
        manifest_path = self.public_root / sub_namespace / "manifests" / manifest_rel
        self._update_manifest(
            manifest_path=manifest_path,
            observed_at_iso=obs_iso,
            image_url_path=url_image_path,
            bounds=bounds,
            is_mock=is_mock,
        )

        # 3. Update latest_meta.json (with monotonicity / pointer protection)
        latest_meta_path = self.public_root / sub_namespace / "latest_meta.json"
        meta_result = self._update_latest_meta(
            latest_meta_path=latest_meta_path,
            observed_at_iso=obs_iso,
            image_url_path=url_image_path,
            bounds=bounds,
            is_mock=is_mock,
        )

        return {
            "observedAt": obs_iso,
            "imagePath": url_image_path,
            "filePath": str(frame_file_path),
            "manifestPath": str(manifest_path),
            "latestMetaPath": str(latest_meta_path),
            "isLatest": meta_result.get("isLatest", True),
        }

    def _update_manifest(
        self,
        manifest_path: Path,
        observed_at_iso: str,
        image_url_path: str,
        bounds: dict,
        is_mock: bool,
    ) -> None:
        """
        Updates day manifest, ensuring deduplication by observedAt and ascending sort.
        """
        frames: list[dict[str, Any]] = []
        if manifest_path.exists():
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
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

        def write_manifest(tmp_path: Path):
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(manifest_data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())

        atomic_write_file(manifest_path, write_manifest)

    def _update_latest_meta(
        self,
        latest_meta_path: Path,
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

        if latest_meta_path.exists():
            try:
                with open(latest_meta_path, "r", encoding="utf-8") as f:
                    current_meta = json.load(f)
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

        def write_latest(tmp_path: Path):
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(new_meta, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())

        atomic_write_file(latest_meta_path, write_latest)
        return {"isLatest": True, "meta": new_meta}
