"""
10°x10° Web Mercator lossless tile splitter & NASA VNP46A4 H5 processor.
Reads from <data_root>/raw/light_pollution/ and publishes atomically to <data_root>/public/.
"""

import os
import json
import math
from pathlib import Path
from typing import Any
import numpy as np
from PIL import Image


def _lat_to_merc(lat_deg: float) -> float:
    r = math.radians(lat_deg)
    return math.log(math.tan(math.pi / 4.0 + r / 2.0))


def _merc_to_lat(merc: float) -> float:
    return math.degrees(2.0 * math.atan(math.exp(merc)) - math.pi / 2.0)


def process_nasa_black_marble_h5(
    data_root: str | Path,
    h5_filename: str = "VNP46A4.A2025001.h30v05.002.2026077004206.h5",
) -> dict[str, Any]:
    import h5py

    root = Path(data_root)
    h5_path = root / "raw" / "light_pollution" / h5_filename
    if not h5_path.exists():
        raise FileNotFoundError(f"H5 file not found: {h5_path}")

    with h5py.File(h5_path, "r") as f:
        grid_group = f["HDFEOS/GRIDS/VIIRS_Grid_DNB_2d/Data Fields"]
        raw_data = grid_group["NearNadir_Composite_Snow_Free"][:]

    src_height, src_width = raw_data.shape
    lat_min, lat_max = 30.0, 40.0
    lon_min, lon_max = 120.0, 130.0

    clean_data = np.nan_to_num(raw_data, nan=0.0)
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

    rgba = np.zeros((out_height, out_width, 4), dtype=np.uint8)
    glow_mask = warped > 0.15
    rad = warped[glow_mask]
    norm = np.clip(np.log10(rad + 1.0) / np.log10(300.0), 0.0, 1.0)

    rgba[glow_mask, 0] = np.clip(180 + norm * 75, 0, 255).astype(np.uint8)
    rgba[glow_mask, 1] = np.clip(80 + (norm ** 0.8) * 175, 0, 255).astype(np.uint8)
    rgba[glow_mask, 2] = np.clip((norm ** 2.2) * 230, 0, 255).astype(np.uint8)
    rgba[glow_mask, 3] = np.clip(50 + (norm ** 0.5) * 190, 40, 240).astype(np.uint8)

    out_dir = root / "public" / "nasa"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_png = out_dir / "nasa_viirs_2025_korea.png"
    tmp_png = out_dir / f"nasa_viirs_2025_korea.png.tmp.{os.getpid()}"

    Image.fromarray(rgba, mode="RGBA").save(tmp_png, format="PNG", optimize=True)
    os.replace(tmp_png, out_png)

    meta = {
        "title": "NASA VIIRS Black Marble 2025 Annual Nighttime Lights",
        "product": "VNP46A4",
        "granule": h5_filename,
        "bounds": {"south": lat_min, "north": lat_max, "west": lon_min, "east": lon_max},
        "width": out_width,
        "height": out_height,
        "fileSizeKb": round(out_png.stat().st_size / 1024, 1),
    }
    out_meta = out_dir / "nasa_viirs_2025_korea_meta.json"
    tmp_meta = out_dir / f"nasa_viirs_2025_korea_meta.json.tmp.{os.getpid()}"
    tmp_meta.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_meta, out_meta)

    return meta


def generate_viirs_grid_tiles(data_root: str | Path) -> dict[str, Any]:
    root = Path(data_root)
    asia_path = root / "raw" / "light_pollution" / "asia2025.png"
    if not asia_path.exists():
        raise FileNotFoundError(f"Raster file not found: {asia_path}")

    Image.MAX_IMAGE_PIXELS = None
    src_img = Image.open(asia_path)
    palette = src_img.getpalette() or [0] * 48
    palette_rgb = [palette[i : i + 3] for i in range(0, 16 * 3, 3)]

    as_lat_max, as_lon_min, ppd, tile_size = 75.0, 60.0, 120.0, 10
    out_dir = root / "public" / "tiles"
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

            crop_arr = np.array(src_img.crop((min_sx, min_sy, max_sx + 1, max_sy + 1)))
            if crop_arr.max() < 2:
                manifest["tiles"][tile_key] = {"hasData": False, "bounds": [lat_min, lat_max, lon_min, lon_max]}
                continue

            warped_p = crop_arr[np.ix_(rel_y, rel_x)]
            rgba_img = np.zeros((out_height, out_width, 4), dtype=np.uint8)
            for idx in range(16):
                mask = warped_p == idx
                if not np.any(mask):
                    continue
                rgb = palette_rgb[idx]
                alpha = 30 if idx == 0 else (0 if idx == 1 else (75 if idx == 2 else (120 if idx == 3 else 180)))
                rgba_img[mask, 0], rgba_img[mask, 1], rgba_img[mask, 2], rgba_img[mask, 3] = rgb[0], rgb[1], rgb[2], alpha

            tile_filename = f"tile_{tile_key}.png"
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
