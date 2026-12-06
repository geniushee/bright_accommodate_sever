"""
10°x10° Web Mercator lossless tile splitter & NASA VNP46A4 H5 processor.
Supports both local filesystem and S3-compatible object storage (MinIO / Cloudflare R2)
via packages.storage.StorageBackend.
"""

from __future__ import annotations

import io
import json
import math
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import numpy as np
from PIL import Image

try:
    from settings import (
        get_nasa_h5_filename,
        get_nasa_image_key,
        get_nasa_meta_key,
    )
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
    from settings import (
        get_nasa_h5_filename,
        get_nasa_image_key,
        get_nasa_meta_key,
    )
    from storage import (
        CACHE_CONTROL_IMMUTABLE,
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )

# Canonical David Lorenz Light Pollution Atlas RGB colors mapped to overlay alpha.
# Using RGB-based matching ensures correctness even when PNG PLTE index order varies.
LORENZ_RGB_ALPHA: dict[tuple[int, int, int], int] = {
    (0, 0, 0): 0,          # Level 0: Natural dark sky / ocean (transparent)
    (34, 34, 34): 35,      # Level 1: Dark grey
    (66, 66, 66): 70,      # Level 2: Light grey
    (20, 47, 114): 110,    # Level 3: Dark blue
    (33, 84, 216): 135,    # Level 4: Bright blue
    (15, 87, 20): 155,     # Level 5: Dark green
    (31, 161, 42): 165,    # Level 6: Bright green
    (110, 100, 30): 175,   # Level 7: Dark yellow
    (184, 166, 37): 180,   # Level 8: Bright yellow
    (191, 100, 30): 185,   # Level 9: Dark orange
    (253, 150, 80): 190,   # Level 10: Bright orange
    (251, 90, 73): 195,    # Level 11: Red
    (251, 153, 138): 200,  # Level 12: Pink
    (160, 160, 160): 205,  # Level 13: Grey-white
    (242, 242, 242): 215,  # Level 14: Off-white
    (255, 255, 255): 220,  # Level 15: Pure white (extreme core)
}


def _lat_to_merc(lat_deg: float) -> float:
    r = math.radians(lat_deg)
    return math.log(math.tan(math.pi / 4.0 + r / 2.0))


def _merc_to_lat(merc: float) -> float:
    return math.degrees(2.0 * math.atan(math.exp(merc)) - math.pi / 2.0)


def _alpha_for_rgb(rgb: tuple[int, int, int]) -> int:
    if rgb in LORENZ_RGB_ALPHA:
        return LORENZ_RGB_ALPHA[rgb]
    # Fallback: nearest canonical color by squared Euclidean distance in RGB space
    nearest = min(
        LORENZ_RGB_ALPHA.keys(),
        key=lambda c: (c[0] - rgb[0]) ** 2 + (c[1] - rgb[1]) ** 2 + (c[2] - rgb[2]) ** 2,
    )
    return LORENZ_RGB_ALPHA[nearest]


# Canonical David Lorenz RGB -> Bortle scale (1..9)
LORENZ_RGB_BORTLE: dict[tuple[int, int, int], int] = {
    (0, 0, 0): 1,
    (34, 34, 34): 1,
    (66, 66, 66): 2,
    (20, 47, 114): 3,
    (33, 84, 216): 3,
    (15, 87, 20): 4,
    (31, 161, 42): 4,
    (110, 100, 30): 4,
    (184, 166, 37): 5,
    (191, 100, 30): 5,
    (253, 150, 80): 6,
    (251, 90, 73): 6,
    (251, 153, 138): 7,
    (160, 160, 160): 7,
    (242, 242, 242): 8,
    (255, 255, 255): 9,
}


def _bortle_for_rgb(rgb: tuple[int, int, int]) -> int:
    if rgb in LORENZ_RGB_BORTLE:
        return LORENZ_RGB_BORTLE[rgb]
    nearest = min(
        LORENZ_RGB_BORTLE.keys(),
        key=lambda c: (c[0] - rgb[0]) ** 2 + (c[1] - rgb[1]) ** 2 + (c[2] - rgb[2]) ** 2,
    )
    return LORENZ_RGB_BORTLE[nearest]


def build_palette_bortle_lut(src_img: Image.Image) -> np.ndarray:
    """Build a (256,) uint8 LUT mapping palette index -> Bortle class (1..9)."""
    palette = src_img.getpalette() or [0] * (256 * 3)
    num_entries = min(256, len(palette) // 3)
    lut = np.ones((256,), dtype=np.uint8)
    for idx in range(num_entries):
        rgb = (palette[idx * 3], palette[idx * 3 + 1], palette[idx * 3 + 2])
        lut[idx] = _bortle_for_rgb(rgb)
    return lut


def _compute_lp_tile_metrics(warped_p: np.ndarray, bortle_lut: np.ndarray) -> dict[str, Any]:
    bortle_arr = bortle_lut[warped_p]
    counts = np.bincount(bortle_arr.ravel(), minlength=10)
    total = int(counts[1:10].sum())
    if total == 0:
        return {
            "minBortle": 1,
            "maxBortle": 1,
            "avgBortle": 1.0,
            "darkSkyRatio": 1.0,
            "darkCategory": "EXCELLENT",
            "bortleHistogram": {"1": 1.0},
        }
    present = [b for b in range(1, 10) if counts[b] > 0]
    min_b = present[0]
    max_b = present[-1]
    avg_b = round(sum(b * int(counts[b]) for b in present) / total, 3)
    dark_ratio = round(int(counts[1:5].sum()) / total, 4)
    if dark_ratio >= 0.7 and avg_b <= 3.0:
        cat = "EXCELLENT"
    elif dark_ratio >= 0.45 and avg_b <= 4.5:
        cat = "GOOD"
    elif avg_b <= 6.0:
        cat = "MODERATE"
    else:
        cat = "URBAN"
    hist = {str(b): round(int(counts[b]) / total, 4) for b in present}
    return {
        "minBortle": min_b,
        "maxBortle": max_b,
        "avgBortle": avg_b,
        "darkSkyRatio": dark_ratio,
        "darkCategory": cat,
        "bortleHistogram": hist,
    }


def build_palette_rgba_lut(src_img: Image.Image) -> np.ndarray:
    """
    Build a (256, 4) uint8 RGBA lookup table from an indexed PNG palette.
    Pure black (0, 0, 0) maps to alpha=0 so empty ocean/dark tiles can be skipped cleanly.
    """
    palette = src_img.getpalette() or [0] * (256 * 3)
    num_entries = min(256, len(palette) // 3)
    lut = np.zeros((256, 4), dtype=np.uint8)
    for idx in range(num_entries):
        rgb = (palette[idx * 3], palette[idx * 3 + 1], palette[idx * 3 + 2])
        alpha = _alpha_for_rgb(rgb)
        lut[idx] = (rgb[0], rgb[1], rgb[2], alpha)
    return lut


def _resolve_backend(
    backend: StorageBackend | None = None,
    data_root: str | Path | None = None,
) -> StorageBackend:
    if backend is not None:
        return backend
    if data_root is not None:
        return LocalStorageBackend(data_root=data_root, url_prefix="/storage")
    return get_storage_backend()


def generate_world_viirs_tiles(
    raw_png_bytes: bytes | None = None,
    raw_key: str = "lightpollution/world2025.png",
    backend: StorageBackend | None = None,
    data_root: str | Path | None = None,
    year: int = 2025,
    source_url: str = "",
    tile_size: int = 10,
    lat_min_bound: int = -65,
    lat_max_bound: int = 75,
    lon_min_bound: int = -180,
    lon_max_bound: int = 180,
    tile_prefix: str = "lightpollution",
) -> dict[str, Any]:
    """
    Split a full-resolution 1/120 deg world light pollution PNG (43200x16800,
    covering lat [-65, 75], lon [-180, 180]) into 10°x10° Web Mercator RGBA PNG tiles
    and upload them along with tiles_manifest.json to the public storage scope.
    """
    store = _resolve_backend(backend=backend, data_root=data_root)
    if raw_png_bytes is None:
        raw_png_bytes = store.get_bytes("raw", raw_key)
        if raw_png_bytes is None:
            raise FileNotFoundError(f"Raw world raster not found in storage: raw/{raw_key}")

    if lat_min_bound < -65 or lat_max_bound > 75 or lat_min_bound >= lat_max_bound:
        raise ValueError(f"Invalid latitude bounds: [{lat_min_bound}, {lat_max_bound}] (allowed: -65..75)")
    if lon_min_bound < -180 or lon_max_bound > 180 or lon_min_bound >= lon_max_bound:
        raise ValueError(f"Invalid longitude bounds: [{lon_min_bound}, {lon_max_bound}] (allowed: -180..180)")

    Image.MAX_IMAGE_PIXELS = None
    src_img = Image.open(io.BytesIO(raw_png_bytes))
    if src_img.mode != "P":
        src_img = src_img.convert("P", palette=Image.Palette.ADAPTIVE, colors=16)

    world_lat_max = 75.0
    world_lon_min = -180.0
    ppd = src_img.width / 360.0  # 120.0 for 43200x16800 full-res world map
    rgba_lut = build_palette_rgba_lut(src_img)
    bortle_lut = build_palette_bortle_lut(src_img)
    prefix = tile_prefix.strip("/")

    manifest: dict[str, Any] = {
        "year": year,
        "source": source_url or f"raw/{raw_key}",
        "resolutionDeg": round(1.0 / ppd, 6),
        "ppd": ppd,
        "tileSizeDeg": tile_size,
        "latMin": lat_min_bound,
        "latMax": lat_max_bound,
        "lonMin": lon_min_bound,
        "lonMax": lon_max_bound,
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tiles": {},
    }

    generated = 0
    skipped_empty = 0

    for lat_min in range(lat_min_bound, lat_max_bound, tile_size):
        lat_max = min(lat_min + tile_size, lat_max_bound)
        span_lat = lat_max - lat_min
        y_merc_min, y_merc_max = _lat_to_merc(lat_min), _lat_to_merc(lat_max)
        out_width = int(round(tile_size * ppd))
        out_height = int(round(out_width * (y_merc_max - y_merc_min) / math.radians(tile_size)))

        merc_ys = y_merc_max - np.linspace(0.0, 1.0, out_height) * (y_merc_max - y_merc_min)
        lats = np.array([_merc_to_lat(my) for my in merc_ys])
        src_y = np.clip(np.round((world_lat_max - lats) * ppd).astype(np.int32), 0, src_img.height - 1)
        min_sy, max_sy = int(src_y.min()), int(src_y.max())
        rel_y = src_y - min_sy

        for lon_min in range(lon_min_bound, lon_max_bound, tile_size):
            lon_max = min(lon_min + tile_size, lon_max_bound)
            span_lon = lon_max - lon_min
            tile_key = f"{lat_min}_{lon_min}"

            cur_width = int(round(span_lon * ppd))
            lons = lon_min + np.linspace(0.0, 1.0, cur_width) * span_lon
            src_x = np.clip(np.round((lons - world_lon_min) * ppd).astype(np.int32), 0, src_img.width - 1)
            min_sx, max_sx = int(src_x.min()), int(src_x.max())
            rel_x = src_x - min_sx

            crop_arr = np.array(src_img.crop((min_sx, min_sy, max_sx + 1, max_sy + 1)), dtype=np.uint8)
            # Fast empty-tile check via alpha channel of cropped pixels
            if int(rgba_lut[crop_arr, 3].max()) == 0:
                manifest["tiles"][tile_key] = {
                    "hasData": False,
                    "bounds": [lat_min, lat_max, lon_min, lon_max],
                }
                skipped_empty += 1
                continue

            warped_p = crop_arr[np.ix_(rel_y, rel_x)]
            tile_metrics = _compute_lp_tile_metrics(warped_p, bortle_lut)
            rgba_img = rgba_lut[warped_p]

            buf = io.BytesIO()
            Image.fromarray(rgba_img, mode="RGBA").save(buf, format="PNG", optimize=True)
            tile_bytes = buf.getvalue()

            tile_filename = f"{year}_tile_{tile_key}.png"
            object_key = f"{prefix}/{tile_filename}"
            tile_url = store.put_bytes(
                scope="public",
                key=object_key,
                data=tile_bytes,
                content_type="image/png",
                cache_control=CACHE_CONTROL_IMMUTABLE,
            )

            manifest["tiles"][tile_key] = {
                "hasData": True,
                "file": tile_filename,
                "url": tile_url,
                "bounds": [lat_min, lat_max, lon_min, lon_max],
                "width": cur_width,
                "height": out_height,
                "sizeKb": round(len(tile_bytes) / 1024, 1),
                "metrics": tile_metrics,
            }
            generated += 1

    manifest_key = f"{prefix}/tiles_manifest.json"
    manifest_url = store.put_json(
        scope="public",
        key=manifest_key,
        payload=manifest,
        cache_control=CACHE_CONTROL_MUTABLE,
    )

    from db.repository import sync_light_pollution_manifest, try_sync_to_db

    db_sync = try_sync_to_db(
        sync_light_pollution_manifest,
        manifest,
        tile_prefix=prefix,
        raw_object_key=raw_key,
    )

    return {
        "backend": store.backend_name,
        "year": year,
        "ppd": ppd,
        "generatedTiles": generated,
        "skippedEmptyTiles": skipped_empty,
        "totalGridCells": generated + skipped_empty,
        "manifestKey": manifest_key,
        "manifestUrl": manifest_url,
        "dbSync": db_sync,
    }


def process_nasa_black_marble_h5(
    data_root: str | Path | None = None,
    h5_filename: str | None = None,
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    """
    Process a large NASA VNP46A4 HDF5 file (~100MB+) safely without buffering the
    entire raw file in RAM: streams from raw storage into a temporary /tmp directory,
    reads via h5py from disk, uploads the output PNG/meta to public storage, and
    automatically deletes the temporary file on exit.
    """
    import h5py

    store = _resolve_backend(backend=backend, data_root=data_root)
    resolved_h5 = (h5_filename or "").strip() or get_nasa_h5_filename()
    raw_key = f"viirs/{resolved_h5}"

    with tempfile.TemporaryDirectory(prefix="starlight_h5_") as tmp_dir:
        tmp_h5_path = Path(tmp_dir) / resolved_h5
        downloaded = store.download_to_file("raw", raw_key, tmp_h5_path)
        if not downloaded:
            raise FileNotFoundError(f"H5 file not found in raw storage: raw/{raw_key}")

        with h5py.File(tmp_h5_path, "r") as f:
            grid_group = f["HDFEOS/GRIDS/VIIRS_Grid_DNB_2d/Data Fields"]
            raw_data = grid_group["NearNadir_Composite_Snow_Free"][:]

        src_height, src_width = raw_data.shape
        lat_min, lat_max = 30.0, 40.0
        lon_min, lon_max = 120.0, 130.0

        clean_data = np.nan_to_num(raw_data, nan=0.0)
        del raw_data
        clean_data[clean_data < 0.0] = 0.0
        clean_data[clean_data > 65000.0] = 0.0

        out_width = src_width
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
        src_x_indices = np.clip(np.round(np.linspace(0, src_width - 1, out_width)).astype(np.int32), 0, src_width - 1)
        warped = clean_data[np.ix_(src_y_indices, src_x_indices)]
        del clean_data

        rgba = np.zeros((out_height, out_width, 4), dtype=np.uint8)
        glow_mask = warped > 0.15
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

        tmp_png_path = Path(tmp_dir) / "nasa_viirs_2025_korea.png"
        Image.fromarray(rgba, mode="RGBA").save(tmp_png_path, format="PNG", optimize=True)
        del rgba
        file_size_kb = round(tmp_png_path.stat().st_size / 1024, 1)

        png_url = store.upload_file(
            scope="public",
            key=get_nasa_image_key(),
            src_path=tmp_png_path,
            content_type="image/png",
            cache_control=CACHE_CONTROL_IMMUTABLE,
        )

    meta = {
        "title": "NASA VIIRS Black Marble 2025 Annual Nighttime Lights",
        "product": "VNP46A4",
        "granule": resolved_h5,
        "imagePath": png_url,
        "bounds": {"south": lat_min, "north": lat_max, "west": lon_min, "east": lon_max},
        "width": out_width,
        "height": out_height,
        "fileSizeKb": file_size_kb,
        "metrics": {
            "meanRadiance": mean_radiance,
            "p95Radiance": p95_radiance,
            "glowPixelRatio": glow_pixel_ratio,
        },
    }
    store.put_json(
        scope="public",
        key=get_nasa_meta_key(),
        payload=meta,
        cache_control=CACHE_CONTROL_MUTABLE,
    )

    from db.repository import sync_vnp46a4_meta, try_sync_to_db

    meta["dbSync"] = try_sync_to_db(
        sync_vnp46a4_meta,
        meta,
        object_key=get_nasa_image_key(),
        raw_object_key=raw_key,
    )

    return meta


def generate_viirs_grid_tiles(data_root: str | Path, year: int = 2025) -> dict[str, Any]:
    """Legacy Asia-only raster splitter retained for backward compatibility."""
    root = Path(data_root)
    asia_path = root / "raw" / "lightpollution" / f"asia{year}.png"
    if not asia_path.exists():
        raise FileNotFoundError(f"Raster file not found: {asia_path}")

    Image.MAX_IMAGE_PIXELS = None
    src_img = Image.open(asia_path)
    rgba_lut = build_palette_rgba_lut(src_img)

    as_lat_max, as_lon_min, ppd, tile_size = 75.0, 60.0, 120.0, 10
    out_dir = root / "public" / "lightpollution"
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "tileSizeDeg": tile_size,
        "latMin": 5,
        "latMax": 75,
        "lonMin": 60,
        "lonMax": 180,
        "ppd": ppd,
        "tiles": {},
    }

    generated = 0
    for lat_min in range(5, 75, tile_size):
        lat_max = lat_min + tile_size
        y_merc_min, y_merc_max = _lat_to_merc(lat_min), _lat_to_merc(lat_max)
        out_width = int(round(tile_size * ppd))
        out_height = int(round(out_width * (y_merc_max - y_merc_min) / math.radians(tile_size)))

        merc_ys = y_merc_max - np.linspace(0.0, 1.0, out_height) * (y_merc_max - y_merc_min)
        lats = np.array([_merc_to_lat(my) for my in merc_ys])
        src_y = np.clip(np.round((as_lat_max - lats) * ppd).astype(np.int32), 0, src_img.height - 1)
        min_sy, max_sy = int(src_y.min()), int(src_y.max())
        rel_y = src_y - min_sy

        for lon_min in range(60, 180, tile_size):
            lon_max = lon_min + tile_size
            tile_key = f"{lat_min}_{lon_min}"
            lons = lon_min + np.linspace(0.0, 1.0, out_width) * tile_size
            src_x = np.clip(np.round((lons - as_lon_min) * ppd).astype(np.int32), 0, src_img.width - 1)
            min_sx, max_sx = int(src_x.min()), int(src_x.max())
            rel_x = src_x - min_sx

            crop_arr = np.array(src_img.crop((min_sx, min_sy, max_sx + 1, max_sy + 1)), dtype=np.uint8)
            if int(rgba_lut[crop_arr, 3].max()) == 0:
                manifest["tiles"][tile_key] = {"hasData": False, "bounds": [lat_min, lat_max, lon_min, lon_max]}
                continue

            warped_p = crop_arr[np.ix_(rel_y, rel_x)]
            tile_metrics = _compute_lp_tile_metrics(warped_p, bortle_lut)
            rgba_img = rgba_lut[warped_p]

            tile_filename = f"{year}_tile_{tile_key}.png"
            tile_path = out_dir / tile_filename
            tmp_tile = out_dir / f"{tile_filename}.tmp.{os.getpid()}"
            Image.fromarray(rgba_img, mode="RGBA").save(tmp_tile, format="PNG", optimize=True)
            os.replace(tmp_tile, tile_path)

            manifest["tiles"][tile_key] = {
                "hasData": True,
                "file": tile_filename,
                "bounds": [lat_min, lat_max, lon_min, lon_max],
                "width": out_width,
                "height": out_height,
                "sizeKb": round(tile_path.stat().st_size / 1024, 1),
            }
            generated += 1

    manifest_path = out_dir / "tiles_manifest.json"
    tmp_manifest = out_dir / f"tiles_manifest.json.tmp.{os.getpid()}"
    tmp_manifest.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_manifest, manifest_path)

    return {"generatedTiles": generated, "manifestPath": str(manifest_path)}
