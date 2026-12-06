"""
Manual batch orchestrator for World Light Pollution Atlas:
  1. Download borderless full-resolution world PNG (1/120 deg, 43200x16800) from
     https://djlorenz.github.io/astronomy/lp/ (or load from local file / existing raw bucket)
  2. Upload raw PNG to raw storage (starlight-raw/lightpollution/world{year}.png)
  3. Generate 10°x10° Web Mercator RGBA tiles for the full world (-65..75, -180..180)
  4. Upload tiles ({year}_tile_{lat}_{lon}.png) and tiles_manifest.json to public storage (starlight-public/lightpollution/*)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

try:
    from storage import StorageBackend, get_storage_backend
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from storage import StorageBackend, get_storage_backend

from .crawler import (
    download_world_light_pollution_png,
    inspect_png_header,
)
from .processor import generate_world_viirs_tiles


def ingest_world_raw(
    year: int = 2025,
    index_url: str | None = None,
    source_url: str | None = None,
    local_file: str | Path | None = None,
    skip_download: bool = False,
    require_full_res: bool = True,
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    """
    Phase 1: Acquire borderless full-res world PNG and upload it to raw storage.
    """
    store = backend or get_storage_backend()
    raw_key = f"lightpollution/world{year}.png"

    if skip_download:
        if not store.exists("raw", raw_key):
            raise FileNotFoundError(
                f"skip_download=True but raw/{raw_key} does not exist in {store.backend_name} storage."
            )
        return {
            "year": year,
            "rawKey": raw_key,
            "sourceUrl": f"raw/{raw_key}",
            "skippedDownload": True,
        }

    if local_file is not None:
        p = Path(local_file)
        if not p.exists():
            raise FileNotFoundError(f"Local raw file not found: {p}")
        png_bytes = p.read_bytes()
        info = inspect_png_header(png_bytes)
        if require_full_res and (info["width"] != 43200 or info["height"] != 16800):
            raise ValueError(
                f"Expected 43200x16800 full-res world PNG, got {info['width']}x{info['height']}"
            )
        meta: dict[str, Any] = {
            "year": year,
            "sourceUrl": f"file://{p.resolve()}",
            "sizeBytes": len(png_bytes),
            **info,
        }
    else:
        png_bytes, meta = download_world_light_pollution_png(
            year=year,
            index_url=index_url,
            source_url=source_url,
            require_full_res=require_full_res,
        )

    raw_uri = store.put_bytes(
        scope="raw",
        key=raw_key,
        data=png_bytes,
        content_type="image/png",
    )

    return {
        **meta,
        "rawKey": raw_key,
        "rawUri": raw_uri,
        "skippedDownload": False,
    }


def run_world_light_pollution_batch(
    year: int = 2025,
    index_url: str | None = None,
    source_url: str | None = None,
    local_file: str | Path | None = None,
    skip_download: bool = False,
    require_full_res: bool = True,
    tile_size: int = 10,
    lat_min: int = -65,
    lat_max: int = 75,
    lon_min: int = -180,
    lon_max: int = 180,
    tile_prefix: str = "lightpollution",
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    """
    End-to-end manual batch: download borderless world PNG -> store in raw bucket
    -> generate 10°x10° Web Mercator tiles -> upload tiles & manifest to public bucket.
    """
    store = backend or get_storage_backend()
    ingest_res = ingest_world_raw(
        year=year,
        index_url=index_url,
        source_url=source_url,
        local_file=local_file,
        skip_download=skip_download,
        require_full_res=require_full_res,
        backend=store,
    )

    tile_res = generate_world_viirs_tiles(
        raw_key=ingest_res["rawKey"],
        backend=store,
        year=year,
        source_url=ingest_res.get("sourceUrl", ""),
        tile_size=tile_size,
        lat_min_bound=lat_min,
        lat_max_bound=lat_max,
        lon_min_bound=lon_min,
        lon_max_bound=lon_max,
        tile_prefix=tile_prefix,
    )

    return {
        "ingest": ingest_res,
        "tiles": tile_res,
    }
