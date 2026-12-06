"""
NASA Black Marble VNP46A3 HDF5 -> Web Mercator RGBA VIIRS tile renderer.

Streams each 10°x10° VNP46A3 HDF5 granule from raw object storage into a
temporary staging directory, projects it to Web Mercator with the Starlight
VIIRS nighttime-lights RGBA colormap, uploads per-tile PNGs to public storage,
and publishes a tiles_manifest.json compatible with the map overlay layer.
"""

from __future__ import annotations

import math
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from settings import get_staging_dir
    from storage import (
        CACHE_CONTROL_IMMUTABLE,
        CACHE_CONTROL_MUTABLE,
        StorageBackend,
        get_storage_backend,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import get_staging_dir
    from storage import (
        CACHE_CONTROL_IMMUTABLE,
        CACHE_CONTROL_MUTABLE,
        StorageBackend,
        get_storage_backend,
    )

from .client import parse_vnp46_filename, tile_to_bounds

DEFAULT_DATASET_CANDIDATES = (
    "NearNadir_Composite_Snow_Free",
    "AllAngle_Composite_Snow_Free",
    "OffNadir_Composite_Snow_Free",
)


def _lat_to_merc(lat_deg: float) -> float:
    r = math.radians(lat_deg)
    return math.log(math.tan(math.pi / 4.0 + r / 2.0))


def _merc_to_lat(merc: float) -> float:
    return math.degrees(2.0 * math.atan(math.exp(merc)) - math.pi / 2.0)


def _resolve_period_slug(discovery: dict[str, Any], files: list[dict[str, Any]]) -> str:
    temporal = str(discovery.get("temporalRange") or "").strip()
    m = re.fullmatch(r"(\d{4}-\d{2})-01\.\.\1-\d{2}", temporal)
    if m:
        return m.group(1)
    if files:
        acq = str(files[0].get("acquisitionDate") or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", acq):
            return acq[:7]
    return re.sub(r"[^0-9A-Za-z._-]+", "_", temporal or "latest")


def render_vnp46a3_h5_to_mercator_png(
    h5_path: str | Path,
    out_png_path: str | Path,
    tile_bounds: dict[str, int | float],
    *,
    dataset_name: str | None = None,
    max_width: int = 2400,
) -> dict[str, Any]:
    """
    Render a single VNP46A3 10°x10° HDF5 granule on disk to a Web Mercator RGBA PNG.
    """
    import h5py
    import numpy as np
    from PIL import Image

    lat_min = float(tile_bounds["south"])
    lat_max = float(tile_bounds["north"])
    lon_min = float(tile_bounds["west"])
    lon_max = float(tile_bounds["east"])

    with h5py.File(h5_path, "r") as f:
        grid_group = f["HDFEOS/GRIDS/VIIRS_Grid_DNB_2d/Data Fields"]
        candidates = (dataset_name,) + DEFAULT_DATASET_CANDIDATES if dataset_name else DEFAULT_DATASET_CANDIDATES
        selected_ds = None
        for cand in candidates:
            if cand and cand in grid_group:
                selected_ds = cand
                break
        if not selected_ds:
            available = ", ".join(sorted(grid_group.keys()))
            raise KeyError(f"No supported radiance dataset found in {h5_path}. Available: {available}")
        raw_data = grid_group[selected_ds][:]

    src_height, src_width = raw_data.shape
    clean_data = np.nan_to_num(raw_data, nan=0.0)
    del raw_data
    clean_data[clean_data < 0.0] = 0.0
    clean_data[clean_data > 65000.0] = 0.0

    out_width = min(src_width, int(max_width))
    y_merc_min = _lat_to_merc(lat_min)
    y_merc_max = _lat_to_merc(lat_max)
    out_height = int(round(out_width * (y_merc_max - y_merc_min) / math.radians(lon_max - lon_min)))

    v_norm = np.linspace(0.0, 1.0, out_height)
    merc_ys = y_merc_max - v_norm * (y_merc_max - y_merc_min)
    sample_lats = np.array([_merc_to_lat(my) for my in merc_ys])
    src_y_indices = np.clip(
        np.round((lat_max - sample_lats) / (lat_max - lat_min) * (src_height - 1)).astype(np.int32),
        0,
        src_height - 1,
    )
    src_x_indices = np.clip(
        np.round(np.linspace(0, src_width - 1, out_width)).astype(np.int32),
        0,
        src_width - 1,
    )
    warped = clean_data[np.ix_(src_y_indices, src_x_indices)]
    del clean_data

    glow_mask = warped > 0.15
    has_data = bool(np.any(glow_mask))
    if not has_data:
        del warped
        return {
            "hasData": False,
            "width": out_width,
            "height": out_height,
            "sizeKb": 0.0,
            "dataset": selected_ds,
        }

    rgba = np.zeros((out_height, out_width, 4), dtype=np.uint8)
    glow_pixel_ratio = round(float(glow_mask.mean()), 4)
    rad = warped[glow_mask]
    mean_radiance = round(float(rad.mean()), 4) if rad.size else 0.0
    p95_radiance = round(float(np.percentile(rad, 95)), 4) if rad.size else 0.0
    del warped
    norm = np.clip(np.log10(rad + 1.0) / np.log10(300.0), 0.0, 1.0)

    rgba[glow_mask, 0] = np.clip(180 + norm * 75, 0, 255).astype(np.uint8)
    rgba[glow_mask, 1] = np.clip(80 + (norm ** 0.8) * 175, 0, 255).astype(np.uint8)
    rgba[glow_mask, 2] = np.clip((norm ** 2.2) * 230, 0, 255).astype(np.uint8)
    rgba[glow_mask, 3] = np.clip(50 + (norm ** 0.5) * 190, 40, 240).astype(np.uint8)

    out_path = Path(out_png_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(out_path, format="PNG", optimize=True)
    del rgba

    return {
        "hasData": True,
        "width": out_width,
        "height": out_height,
        "sizeKb": round(out_path.stat().st_size / 1024, 1),
        "dataset": selected_ds,
        "metrics": {
            "meanRadiance": mean_radiance,
            "p95Radiance": p95_radiance,
            "glowPixelRatio": glow_pixel_ratio,
        },
    }


def render_vnp46a3_tiles(
    ingest_result: dict[str, Any],
    discovery: dict[str, Any],
    *,
    public_prefix: str = "nasa/vnp46a3",
    publish_latest: bool = True,
    dataset_name: str | None = None,
    max_width: int = 2400,
    staging_dir: str | Path | None = None,
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    """
    Phase 3: Stream each ingested VNP46A3 HDF5 granule from raw storage, render a
    10°x10° Web Mercator RGBA PNG tile, upload to public storage, and publish
    tiles_manifest.json (and optionally latest_manifest.json).
    """
    store = backend or get_storage_backend()
    prefix = public_prefix.strip("/")
    files = list(ingest_result.get("files") or [])
    period_slug = _resolve_period_slug(discovery, files)
    period_prefix = f"{prefix}/{period_slug}"

    bounds = discovery.get("bounds") or {}
    manifest: dict[str, Any] = {
        "product": discovery.get("product", "VNP46A3"),
        "archiveSet": discovery.get("archiveSet"),
        "period": period_slug,
        "temporalRange": discovery.get("temporalRange"),
        "region": discovery.get("region"),
        "tileSizeDeg": 10,
        "latMin": int(bounds.get("south", 20)),
        "latMax": int(bounds.get("north", 50)),
        "lonMin": int(bounds.get("west", 100)),
        "lonMax": int(bounds.get("east", 150)),
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tiles": {},
    }

    staging_root = Path(staging_dir or get_staging_dir())
    staging_root.mkdir(parents=True, exist_ok=True)

    rendered = 0
    skipped_empty = 0

    with tempfile.TemporaryDirectory(prefix="vnp46a3_render_", dir=str(staging_root)) as tmp_dir:
        tmp_root = Path(tmp_dir)

        for item in files:
            if item.get("status") not in ("downloaded", "skipped_existing"):
                continue

            raw_key = str(item["rawKey"])
            name = str(item["name"])
            tile_id = item.get("tile")
            tile_bounds = item.get("bounds")
            if not tile_bounds:
                parsed = parse_vnp46_filename(name)
                if parsed:
                    tile_id = parsed["tile"]
                    tile_bounds = parsed["bounds"]
                elif tile_id:
                    tile_bounds = tile_to_bounds(str(tile_id))
            if not tile_bounds:
                continue

            lat_min = int(tile_bounds["south"])
            lat_max = int(tile_bounds["north"])
            lon_min = int(tile_bounds["west"])
            lon_max = int(tile_bounds["east"])
            tile_key = f"{lat_min}_{lon_min}"

            tmp_h5 = tmp_root / name
            tmp_png = tmp_root / f"tile_{tile_key}.png"
            try:
                ok = store.download_to_file("raw", raw_key, tmp_h5)
                if not ok:
                    raise FileNotFoundError(f"VNP46A3 H5 not found in raw storage: raw/{raw_key}")

                render_info = render_vnp46a3_h5_to_mercator_png(
                    tmp_h5,
                    tmp_png,
                    tile_bounds=tile_bounds,
                    dataset_name=dataset_name,
                    max_width=max_width,
                )

                if not render_info["hasData"]:
                    manifest["tiles"][tile_key] = {
                        "hasData": False,
                        "tile": tile_id,
                        "granule": name,
                        "bounds": [lat_min, lat_max, lon_min, lon_max],
                    }
                    skipped_empty += 1
                    continue

                tile_filename = f"tile_{tile_key}.png"
                object_key = f"{period_prefix}/{tile_filename}"
                tile_url = store.upload_file(
                    scope="public",
                    key=object_key,
                    src_path=tmp_png,
                    content_type="image/png",
                    cache_control=CACHE_CONTROL_IMMUTABLE,
                )
                print(
                    f"[VNP46A3 Render] {period_slug} {tile_id} -> public/{object_key} "
                    f"({render_info['width']}x{render_info['height']}, {render_info['sizeKb']} KB)",
                    file=sys.stderr,
                    flush=True,
                )

                manifest["tiles"][tile_key] = {
                    "hasData": True,
                    "tile": tile_id,
                    "granule": name,
                    "rawKey": raw_key,
                    "dataset": render_info["dataset"],
                    "file": tile_filename,
                    "url": tile_url,
                    "bounds": [lat_min, lat_max, lon_min, lon_max],
                    "width": render_info["width"],
                    "height": render_info["height"],
                    "sizeKb": render_info["sizeKb"],
                    "metrics": render_info.get("metrics"),
                }
                rendered += 1
            finally:
                for p in (tmp_h5, tmp_png):
                    if p.exists():
                        try:
                            p.unlink()
                        except OSError:
                            pass

    manifest_key = f"{period_prefix}/tiles_manifest.json"
    manifest_url = store.put_json(
        scope="public",
        key=manifest_key,
        payload=manifest,
        cache_control=CACHE_CONTROL_MUTABLE,
    )

    latest_manifest_url: str | None = None
    if publish_latest:
        latest_manifest_url = store.put_json(
            scope="public",
            key=f"{prefix}/latest_manifest.json",
            payload=manifest,
            cache_control=CACHE_CONTROL_MUTABLE,
        )

    from db.repository import sync_vnp46a3_manifest, try_sync_to_db

    db_sync = try_sync_to_db(
        sync_vnp46a3_manifest,
        manifest,
        public_prefix=prefix,
        activate=publish_latest,
    )

    return {
        "backend": store.backend_name,
        "period": period_slug,
        "renderedTiles": rendered,
        "skippedEmptyTiles": skipped_empty,
        "manifestKey": manifest_key,
        "manifestUrl": manifest_url,
        "latestManifestUrl": latest_manifest_url,
        "dbSync": db_sync,
    }
