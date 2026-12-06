"""
End-to-end 10-minute batch orchestrator for KMA GEO-KOMPSAT-2A (GK2A) satellite imagery:

  Phase 1 (fetch_gk2a_raw_frame):
    Fetches a 10-minute GK2A raw PNG image (default: East Asia 'ea', channel 'ir105')
    from KMA OpenAPI (SatlitImgInfoService/getInsightSatlit) with direct repository
    fallback, and stores the unmodified original in raw object storage:
      raw/<sub_namespace>/YYYYMMDD/HHMM.png

  Phase 2 (tile_and_publish_gk2a_frame):
    Reads the stored raw image, reprojects and slices it into 10°x10° Web Mercator
    RGBA cloud tiles matching the VIIRS VNP46A3 East Asia grid (lat 20..50, lon 100..150),
    and publishes the tiles and manifests to public service storage:
      public/<sub_namespace>/YYYYMMDD/HHMM_tile_{lat}_{lon}.png
      public/<sub_namespace>/YYYYMMDD/HHMM_tiles_manifest.json
      public/<sub_namespace>/manifests/YYYYMMDD.json
      public/<sub_namespace>/latest_meta.json
"""

from __future__ import annotations

import io
import sys
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable

from PIL import Image

try:
    from settings import (
        get_gk2a_data_type,
        get_gk2a_default_area,
        get_gk2a_namespace,
        get_gk2a_tile_bounds,
        get_gk2a_tile_size,
        get_gk2a_tile_width,
        get_kma_service_key,
    )
    from storage import StorageBackend
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import (
        get_gk2a_data_type,
        get_gk2a_default_area,
        get_gk2a_namespace,
        get_gk2a_tile_bounds,
        get_gk2a_tile_size,
        get_gk2a_tile_width,
        get_kma_service_key,
    )
    from storage import StorageBackend

from .kma_client import KST, fetch_gk2a_image_data, round_down_10min
from .processor import DEFAULT_CLOUD_THRESHOLD, slice_satellite_to_mercator_tiles
from .storage import SatelliteStorage, format_utc_iso, parse_utc_iso


def format_kst_iso(dt: datetime) -> str:
    """Format a datetime as KST (+09:00) ISO-8601 string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%dT%H:%M:%S+09:00")


def parse_slot_time(
    value: str | datetime | None,
    *,
    default_tz: tzinfo = KST,
) -> datetime | None:
    """
    Parse ISO-8601 or YYYYMMDDHHMM time string into a UTC 10-minute slot datetime.
    Naive inputs (without explicit 'Z' or +/-HH:MM offset) are interpreted in `default_tz`
    (KST / Asia/Seoul +09:00 by default).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value.replace(tzinfo=default_tz) if value.tzinfo is None else value
        return round_down_10min(dt)
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if cleaned.isdigit() and len(cleaned) == 12:
        dt = datetime.strptime(cleaned, "%Y%m%d%H%M").replace(tzinfo=default_tz)
        return round_down_10min(dt)

    iso_str = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return round_down_10min(dt)


def _resolve_storage(
    storage: SatelliteStorage | None = None,
    backend: StorageBackend | None = None,
) -> SatelliteStorage:
    if storage is not None:
        return storage
    if backend is not None:
        return SatelliteStorage(backend=backend)
    return SatelliteStorage.from_env()


def fetch_gk2a_raw_frame(
    *,
    target_time: str | datetime | None = None,
    default_tz: tzinfo = KST,
    service_key: str | None = None,
    area: str | None = None,
    data_type: str | None = None,
    sub_namespace: str | None = None,
    overwrite: bool = False,
    skip_download: bool = False,
    allow_fallback_slots: bool | None = None,
    max_fallback_slots: int = 12,
    dry_run: bool = False,
    storage: SatelliteStorage | None = None,
    backend: StorageBackend | None = None,
    bytes_fetcher: Callable[[str, dict[str, str], int], bytes] | None = None,
) -> dict[str, Any]:
    """
    Phase 1: Acquire a 10-minute GK2A raw PNG and store it in raw storage.
    Raises RuntimeError on real fetch failures (never substitutes mock data).
    """
    store = _resolve_storage(storage=storage, backend=backend)
    resolved_area = (area or get_gk2a_default_area()).lower()
    resolved_type = (data_type or get_gk2a_data_type()).lower()
    ns = (sub_namespace or get_gk2a_namespace()).strip("/")
    resolved_slot = parse_slot_time(target_time, default_tz=default_tz)

    # Check existing raw frame when skip_download is requested or exact target slot exists
    if resolved_slot is not None:
        raw_key = store.get_raw_frame_key(resolved_slot, sub_namespace=ns)
        if skip_download:
            raw_bytes = store.load_raw_frame(resolved_slot, sub_namespace=ns)
            if raw_bytes is None:
                raise FileNotFoundError(
                    f"skip_download=True but raw frame not found: raw/{raw_key}"
                )
            with Image.open(io.BytesIO(raw_bytes)) as img:
                width, height = img.size
            return {
                "observedAt": format_utc_iso(resolved_slot),
                "observedAtKst": format_kst_iso(resolved_slot),
                "area": resolved_area,
                "dataType": resolved_type,
                "subNamespace": ns,
                "rawKey": raw_key,
                "sizeBytes": len(raw_bytes),
                "width": width,
                "height": height,
                "sourceUrl": None,
                "status": "reused_existing",
            }

        if not overwrite and store.raw_frame_exists(resolved_slot, sub_namespace=ns):
            raw_bytes = store.load_raw_frame(resolved_slot, sub_namespace=ns) or b""
            width, height = (0, 0)
            if raw_bytes:
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    width, height = img.size
            return {
                "observedAt": format_utc_iso(resolved_slot),
                "observedAtKst": format_kst_iso(resolved_slot),
                "area": resolved_area,
                "dataType": resolved_type,
                "subNamespace": ns,
                "rawKey": raw_key,
                "sizeBytes": len(raw_bytes),
                "width": width,
                "height": height,
                "sourceUrl": None,
                "status": "skipped_existing",
            }
    elif skip_download:
        raise ValueError("target_time must be provided when skip_download=True.")

    if dry_run:
        plan_slot = resolved_slot or round_down_10min()
        return {
            "observedAt": format_utc_iso(plan_slot),
            "observedAtKst": format_kst_iso(plan_slot),
            "area": resolved_area,
            "dataType": resolved_type,
            "subNamespace": ns,
            "rawKey": store.get_raw_frame_key(plan_slot, sub_namespace=ns),
            "sizeBytes": 0,
            "width": 0,
            "height": 0,
            "sourceUrl": None,
            "status": "dry_run",
        }

    resolved_key = service_key if service_key is not None else get_kma_service_key()
    raw_bytes, obs_dt, source_url = fetch_gk2a_image_data(
        service_key=resolved_key,
        area=resolved_area,
        data_type=resolved_type,
        target_time=resolved_slot,
        allow_fallback_slots=allow_fallback_slots,
        max_fallback_slots=max_fallback_slots,
        bytes_fetcher=bytes_fetcher,
    )

    with Image.open(io.BytesIO(raw_bytes)) as img:
        width, height = img.size

    raw_key = store.get_raw_frame_key(obs_dt, sub_namespace=ns)
    if not overwrite and store.raw_frame_exists(obs_dt, sub_namespace=ns):
        return {
            "observedAt": format_utc_iso(obs_dt),
            "observedAtKst": format_kst_iso(obs_dt),
            "area": resolved_area,
            "dataType": resolved_type,
            "subNamespace": ns,
            "rawKey": raw_key,
            "sizeBytes": len(raw_bytes),
            "width": width,
            "height": height,
            "sourceUrl": source_url,
            "status": "skipped_existing",
        }

    raw_path = store.save_raw_frame(
        raw_bytes=raw_bytes,
        observed_at=obs_dt,
        sub_namespace=ns,
    )
    return {
        "observedAt": format_utc_iso(obs_dt),
        "observedAtKst": format_kst_iso(obs_dt),
        "area": resolved_area,
        "dataType": resolved_type,
        "subNamespace": ns,
        "rawKey": raw_key,
        "rawPath": str(raw_path),
        "sizeBytes": len(raw_bytes),
        "width": width,
        "height": height,
        "sourceUrl": source_url,
        "status": "downloaded",
    }


def tile_and_publish_gk2a_frame(
    raw_info: dict[str, Any],
    *,
    lat_min: int | None = None,
    lat_max: int | None = None,
    lon_min: int | None = None,
    lon_max: int | None = None,
    tile_size: int | None = None,
    tile_width: int | None = None,
    threshold: int = DEFAULT_CLOUD_THRESHOLD,
    projection: str = "auto",
    skip_empty: bool = True,
    is_mock: bool = False,
    dry_run: bool = False,
    storage: SatelliteStorage | None = None,
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    """
    Phase 2: Read the raw GK2A image from raw storage, slice it into 10°x10° Web Mercator
    RGBA tiles covering the VIIRS East Asia grid (default: lat 20..50, lon 100..150),
    and publish tiles + manifests to public storage.
    """
    store = _resolve_storage(storage=storage, backend=backend)
    d_lat_min, d_lat_max, d_lon_min, d_lon_max = get_gk2a_tile_bounds()
    r_lat_min = d_lat_min if lat_min is None else int(lat_min)
    r_lat_max = d_lat_max if lat_max is None else int(lat_max)
    r_lon_min = d_lon_min if lon_min is None else int(lon_min)
    r_lon_max = d_lon_max if lon_max is None else int(lon_max)
    r_tile_size = get_gk2a_tile_size() if tile_size is None else int(tile_size)
    r_tile_width = get_gk2a_tile_width() if tile_width is None else int(tile_width)

    obs_iso = str(raw_info["observedAt"])
    obs_dt = parse_utc_iso(obs_iso)
    ns = str(raw_info.get("subNamespace") or get_gk2a_namespace()).strip("/")
    area = str(raw_info.get("area") or get_gk2a_default_area()).lower()
    data_type = str(raw_info.get("dataType") or get_gk2a_data_type()).lower()
    raw_key = str(raw_info.get("rawKey") or store.get_raw_frame_key(obs_dt, sub_namespace=ns))

    if dry_run or raw_info.get("status") == "dry_run":
        return {
            "observedAt": obs_iso,
            "area": area,
            "dataType": data_type,
            "bounds": {
                "south": float(r_lat_min),
                "north": float(r_lat_max),
                "west": float(r_lon_min),
                "east": float(r_lon_max),
            },
            "tileSizeDeg": r_tile_size,
            "status": "dry_run",
        }

    raw_bytes = store.backend.get_bytes("raw", raw_key)
    if raw_bytes is None:
        raise FileNotFoundError(f"Raw GK2A image not found in storage: raw/{raw_key}")

    with Image.open(io.BytesIO(raw_bytes)) as raw_img:
        tile_result = slice_satellite_to_mercator_tiles(
            raw_img,
            area=area,
            lat_min=r_lat_min,
            lat_max=r_lat_max,
            lon_min=r_lon_min,
            lon_max=r_lon_max,
            tile_size=r_tile_size,
            tile_width=r_tile_width,
            threshold=threshold,
            projection=projection,
            apply_cloud_mask=True,
            skip_empty=skip_empty,
        )

    publish_result = store.save_public_tiled_frame(
        tile_result=tile_result,
        observed_at=obs_dt,
        sub_namespace=ns,
        area=area,
        data_type=data_type,
        raw_key=raw_key,
        is_mock=is_mock,
    )
    publish_result["status"] = "published"
    return publish_result


def run_satellite_batch(
    *,
    target_time: str | datetime | None = None,
    default_tz: tzinfo = KST,
    service_key: str | None = None,
    area: str | None = None,
    data_type: str | None = None,
    sub_namespace: str | None = None,
    lat_min: int | None = None,
    lat_max: int | None = None,
    lon_min: int | None = None,
    lon_max: int | None = None,
    tile_size: int | None = None,
    tile_width: int | None = None,
    threshold: int = DEFAULT_CLOUD_THRESHOLD,
    projection: str = "auto",
    skip_empty: bool = True,
    overwrite: bool = False,
    skip_download: bool = False,
    allow_fallback_slots: bool | None = None,
    max_fallback_slots: int = 12,
    dry_run: bool = False,
    storage: SatelliteStorage | None = None,
    backend: StorageBackend | None = None,
    bytes_fetcher: Callable[[str, dict[str, str], int], bytes] | None = None,
) -> dict[str, Any]:
    """
    End-to-end 10-minute GK2A batch:
      Phase 1: Fetch raw 10-minute GK2A image -> raw/<ns>/YYYYMMDD/HHMM.png
      Phase 2: Slice East Asia (lat 20..50, lon 100..150, 10°x10°) Web Mercator tiles
               -> public/<ns>/YYYYMMDD/HHMM_tile_{lat}_{lon}.png + manifests + latest_meta.json
    """
    store = _resolve_storage(storage=storage, backend=backend)

    raw_info = fetch_gk2a_raw_frame(
        target_time=target_time,
        default_tz=default_tz,
        service_key=service_key,
        area=area,
        data_type=data_type,
        sub_namespace=sub_namespace,
        overwrite=overwrite,
        skip_download=skip_download,
        allow_fallback_slots=allow_fallback_slots,
        max_fallback_slots=max_fallback_slots,
        dry_run=dry_run,
        storage=store,
        bytes_fetcher=bytes_fetcher,
    )

    tile_info = tile_and_publish_gk2a_frame(
        raw_info,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
        tile_size=tile_size,
        tile_width=tile_width,
        threshold=threshold,
        projection=projection,
        skip_empty=skip_empty,
        dry_run=dry_run,
        storage=store,
    )

    return {
        "backend": store.backend.backend_name,
        "raw": raw_info,
        "tiles": tile_info,
    }


def run_satellite_backfill(
    start_time: str | datetime,
    end_time: str | datetime,
    *,
    default_tz: tzinfo = KST,
    **kwargs: Any,
) -> dict[str, Any]:
    """
    Run 10-minute GK2A batch sequentially across [start_time, end_time] (inclusive).
    Naive start_time/end_time strings default to KST (+09:00).
    """
    start_slot = parse_slot_time(start_time, default_tz=default_tz)
    end_slot = parse_slot_time(end_time, default_tz=default_tz)
    if start_slot is None or end_slot is None or start_slot > end_slot:
        raise ValueError(f"Invalid backfill range: start={start_time!r}, end={end_time!r}")

    results: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    cursor = start_slot
    while cursor <= end_slot:
        try:
            res = run_satellite_batch(
                target_time=cursor,
                default_tz=default_tz,
                allow_fallback_slots=False,
                **kwargs,
            )
            results.append(res)
        except Exception as exc:
            failed.append(
                {
                    "slot": format_utc_iso(cursor),
                    "slotKst": format_kst_iso(cursor),
                    "error": str(exc),
                }
            )
        cursor += timedelta(minutes=10)

    return {
        "start": format_utc_iso(start_slot),
        "startKst": format_kst_iso(start_slot),
        "end": format_utc_iso(end_slot),
        "endKst": format_kst_iso(end_slot),
        "processed": len(results),
        "failedCount": len(failed),
        "failed": failed,
        "results": results,
    }
