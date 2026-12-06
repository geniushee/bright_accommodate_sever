"""
Satellite image processor for KMA GK2A imagery.
Includes IR105 cloud masking, GK2A Lambert Conformal Conic (LCC) georeferencing,
and 10°x10° Web Mercator RGBA tile slicing aligned with VIIRS VNP46A3 East Asia tiles
(lat 20..50, lon 100..150).
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

# 한반도 영역 (ko) 표준 좌표 바운딩 박스
KO_BOUNDS = {
    "south": 28.0,
    "north": 44.0,
    "west": 120.0,
    "east": 134.0,
}

# 동아시아 영역 (ea) 원본 커버리지 근사 바운딩 박스
EA_BOUNDS = {
    "south": 12.0,
    "north": 52.0,
    "west": 105.0,
    "east": 155.0,
}

# VIIRS (VNP46A3) 동아시아 영역과 동일한 서비스 타일 바운딩 박스 (10°x10° 격자, 3x5=15타일)
EAST_ASIA_TILE_BOUNDS = {
    "south": 20.0,
    "north": 50.0,
    "west": 100.0,
    "east": 150.0,
}

DEFAULT_TILE_SIZE_DEG = 10
DEFAULT_CLOUD_THRESHOLD = 145
_OVERLAY_CHROMA_THRESHOLD = 10

# GK2A 표준 Lambert Conformal Conic (LCC) 투영 파라미터
# Reference: KMA NMSC GK2A AMI L1B projection specification (2km resolution)
_GK2A_LCC_RADIUS_KM = 6371.00877
_GK2A_LCC_LAT1_DEG = 30.0
_GK2A_LCC_LAT2_DEG = 60.0
_GK2A_LCC_LON0_DEG = 126.0
_GK2A_LCC_LAT0_DEG = 38.0

_GK2A_LCC_PROFILES: dict[str, dict[str, float]] = {
    "lcc_ea": {
        "ref_width": 3000.0,
        "ref_height": 2600.0,
        "dx_km": 2.0,
        "xo": 1500.0,
        "yo": 1300.0,
    },
    "lcc_ko": {
        "ref_width": 900.0,
        "ref_height": 900.0,
        "dx_km": 2.0,
        "xo": 450.0,
        "yo": 450.0,
    },
}


def _lat_to_merc(lat_deg: float) -> float:
    r = math.radians(lat_deg)
    return math.log(math.tan(math.pi / 4.0 + r / 2.0))


def _merc_to_lat(merc: float) -> float:
    return math.degrees(2.0 * math.atan(math.exp(merc)) - math.pi / 2.0)


def _lcc_constants() -> tuple[float, float, float]:
    """Precompute Lambert Conformal Conic constants (n, F, rho0) in km."""
    lat1 = math.radians(_GK2A_LCC_LAT1_DEG)
    lat2 = math.radians(_GK2A_LCC_LAT2_DEG)
    lat0 = math.radians(_GK2A_LCC_LAT0_DEG)

    sn = math.log(math.cos(lat1) / math.cos(lat2)) / math.log(
        math.tan(math.pi / 4.0 + lat2 / 2.0) / math.tan(math.pi / 4.0 + lat1 / 2.0)
    )
    sf = (math.cos(lat1) * (math.tan(math.pi / 4.0 + lat1 / 2.0) ** sn)) / sn
    rho0 = _GK2A_LCC_RADIUS_KM * sf / (math.tan(math.pi / 4.0 + lat0 / 2.0) ** sn)
    return sn, sf, rho0


_LCC_N, _LCC_F, _LCC_RHO0 = _lcc_constants()


def latlon_to_gk2a_lcc_pixel(
    lats: np.ndarray,
    lons: np.ndarray,
    src_width: int,
    src_height: int,
    profile_name: str = "lcc_ea",
) -> tuple[np.ndarray, np.ndarray]:
    """
    Map geographic (lat, lon) arrays in degrees to pixel coordinates (x, y)
    on a GK2A LCC image (ea020lc or ko020lc), automatically scaling when the
    source PNG differs from the canonical 2km reference dimensions.
    """
    profile = _GK2A_LCC_PROFILES[profile_name]
    lat_rad = np.radians(lats)
    dlon_rad = np.radians(lons - _GK2A_LCC_LON0_DEG)

    rho = _GK2A_LCC_RADIUS_KM * _LCC_F / np.power(np.tan(math.pi / 4.0 + lat_rad / 2.0), _LCC_N)
    theta = _LCC_N * dlon_rad

    x_km = rho * np.sin(theta)
    y_km = _LCC_RHO0 - rho * np.cos(theta)

    col_ref = profile["xo"] + x_km / profile["dx_km"]
    row_ref = profile["yo"] - y_km / profile["dx_km"]

    scale_x = src_width / profile["ref_width"]
    scale_y = src_height / profile["ref_height"]
    return col_ref * scale_x, row_ref * scale_y


def latlon_to_equirectangular_pixel(
    lats: np.ndarray,
    lons: np.ndarray,
    src_width: int,
    src_height: int,
    source_bounds: dict[str, float],
) -> tuple[np.ndarray, np.ndarray]:
    """Map geographic (lat, lon) arrays linearly to pixel coordinates on an equirectangular image."""
    south = float(source_bounds["south"])
    north = float(source_bounds["north"])
    west = float(source_bounds["west"])
    east = float(source_bounds["east"])

    col = (lons - west) / (east - west) * (src_width - 1)
    row = (north - lats) / (north - south) * (src_height - 1)
    return col, row


def strip_kma_header(
    img: Image.Image,
    profile_name: str = "lcc_ea",
) -> Image.Image:
    """
    Strip the top KMA title banner (e.g. 13px dark bar on 600x533 EA thumbnails)
    when the image height exceeds the canonical LCC map aspect ratio.
    """
    profile = _GK2A_LCC_PROFILES.get(profile_name)
    if not profile:
        return img

    w, h = img.size
    expected_h = int(round(w * profile["ref_height"] / profile["ref_width"]))
    extra_h = h - expected_h
    if 4 <= extra_h <= max(40, int(h * 0.08)):
        # Verify the extra top band is darker than a typical map strip or contains banner text
        top_strip = np.array(img.crop((0, 0, w, extra_h)).convert("L"), dtype=np.float32)
        if float(top_strip.mean()) < 130.0:
            return img.crop((0, extra_h, w, h))
    return img


def clean_kma_color_overlays(
    img: Image.Image,
    chroma_threshold: int = _OVERLAY_CHROMA_THRESHOLD,
    inpaint_iterations: int = 8,
) -> np.ndarray:
    """
    Convert a KMA rendered IR105 PNG into a clean float32 grayscale array by:
      1. Detecting colored map overlays (yellow coastlines, borders, lat/lon grids,
         text labels, and agency logo) via RGB chroma (max(R,G,B) - min(R,G,B)).
         Pure IR105 satellite pixels are achromatic (R == G == B).
      2. Dilating the overlay mask by 1px to catch anti-aliased yellow fringes.
      3. Inpainting masked pixels using iterative 8-neighbor diffusion from surrounding
         valid grayscale satellite pixels so coastlines do not appear as fake clouds.
    """
    if img.mode in ("L", "I", "F", "1"):
        return np.array(img.convert("L"), dtype=np.float32)

    rgb = np.array(img.convert("RGB"), dtype=np.int16)
    chroma = np.max(rgb, axis=-1) - np.min(rgb, axis=-1)
    overlay_mask = chroma > chroma_threshold

    gray = (
        0.299 * rgb[..., 0].astype(np.float32)
        + 0.587 * rgb[..., 1].astype(np.float32)
        + 0.114 * rgb[..., 2].astype(np.float32)
    )

    if not np.any(overlay_mask):
        return gray

    # 1px 4-neighbor dilation to remove anti-aliased colored edges around coastlines/grids
    dilated = overlay_mask.copy()
    dilated[1:, :] |= overlay_mask[:-1, :]
    dilated[:-1, :] |= overlay_mask[1:, :]
    dilated[:, 1:] |= overlay_mask[:, :-1]
    dilated[:, :-1] |= overlay_mask[:, 1:]

    # Also mask out extreme-low-brightness pure-black borders of the bottom-left KMA logo box
    valid = ~dilated
    filled = np.where(valid, gray, 0.0)

    # Iterative masked neighbor diffusion (8-connected)
    shifts = (
        (-1, 0), (1, 0), (0, -1), (0, 1),
        (-1, -1), (-1, 1), (1, -1), (1, 1),
    )
    h, w = gray.shape
    for _ in range(max(1, int(inpaint_iterations))):
        missing = ~valid
        if not np.any(missing):
            break
        acc = np.zeros((h, w), dtype=np.float32)
        cnt = np.zeros((h, w), dtype=np.float32)
        for dy, dx in shifts:
            y_src_start = max(0, -dy)
            y_src_end = min(h, h - dy)
            x_src_start = max(0, -dx)
            x_src_end = min(w, w - dx)

            y_dst_start = max(0, dy)
            y_dst_end = min(h, h + dy)
            x_dst_start = max(0, dx)
            x_dst_end = min(w, w + dx)

            nbr_valid = valid[y_src_start:y_src_end, x_src_start:x_src_end]
            nbr_vals = filled[y_src_start:y_src_end, x_src_start:x_src_end]
            acc[y_dst_start:y_dst_end, x_dst_start:x_dst_end] += np.where(nbr_valid, nbr_vals, 0.0)
            cnt[y_dst_start:y_dst_end, x_dst_start:x_dst_end] += nbr_valid.astype(np.float32)

        fillable = missing & (cnt > 0)
        if not np.any(fillable):
            break
        filled[fillable] = acc[fillable] / cnt[fillable]
        valid[fillable] = True

    return filled


def _bilinear_sample_2d(
    arr: np.ndarray,
    src_x: np.ndarray,
    src_y: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Bilinearly sample a 2D float32 array at floating-point coordinates (src_x, src_y).
    Returns (sampled_values, in_bounds_mask).
    """
    h, w = arr.shape
    in_bounds = (src_x >= 0.0) & (src_x <= float(w - 1)) & (src_y >= 0.0) & (src_y <= float(h - 1))

    cx = np.clip(src_x, 0.0, float(w - 1))
    cy = np.clip(src_y, 0.0, float(h - 1))

    x0 = np.floor(cx).astype(np.int32)
    y0 = np.floor(cy).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)

    wx = (cx - x0).astype(np.float32)
    wy = (cy - y0).astype(np.float32)

    v00 = arr[y0, x0]
    v01 = arr[y0, x1]
    v10 = arr[y1, x0]
    v11 = arr[y1, x1]

    sampled = (
        v00 * (1.0 - wx) * (1.0 - wy)
        + v01 * wx * (1.0 - wy)
        + v10 * (1.0 - wx) * wy
        + v11 * wx * wy
    )
    sampled = np.where(in_bounds, sampled, 0.0)
    return sampled, in_bounds


def _gray_to_cloud_rgba(
    sampled: np.ndarray,
    in_bounds: np.ndarray,
    threshold: int = DEFAULT_CLOUD_THRESHOLD,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Convert a 2D IR105 grayscale array into an RGBA cloud overlay with smooth
    alpha ramp (smoothstep) and cool-white-to-bright-white cloud shading.
    Returns (rgba_uint8, cloud_mask_bool).
    """
    h, w = sampled.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)

    cloud_mask = in_bounds & (sampled > float(threshold))
    denom = max(1.0, 255.0 - float(threshold))
    t = np.clip((sampled - float(threshold)) / denom, 0.0, 1.0)

    # Smoothstep curve eliminates harsh edge cutoffs and suppresses cold-ground noise
    smooth = t * t * (3.0 - 2.0 * t)
    alpha = (np.power(smooth, 0.85) * 215.0).astype(np.uint8)

    # Subtle shading: thinner low clouds slightly cool-blue, thick high clouds crisp white
    rgba[..., 0] = np.clip(218.0 + t * 34.0, 0, 255).astype(np.uint8)
    rgba[..., 1] = np.clip(234.0 + t * 20.0, 0, 255).astype(np.uint8)
    rgba[..., 2] = np.clip(250.0 + t * 5.0, 0, 255).astype(np.uint8)
    rgba[..., 3] = np.where(cloud_mask, alpha, 0)
    return rgba, cloud_mask


def process_cloud_mask(raw_img: Image.Image, threshold: int = DEFAULT_CLOUD_THRESHOLD) -> Image.Image:
    """
    적외선(IR 10.5µm) 영상에서 컬러 오버레이(해안선/격자선)를 제거한 뒤 구름 영역만
    반투명 화이트/소프트블루로 추출하고 맑은 하늘/배경은 투명(Alpha=0)으로 마스킹.
    """
    arr = clean_kma_color_overlays(raw_img)
    in_bounds = np.ones(arr.shape, dtype=bool)
    rgba, _ = _gray_to_cloud_rgba(arr, in_bounds, threshold=threshold)

    result = Image.fromarray(rgba, "RGBA")
    result = result.filter(ImageFilter.GaussianBlur(radius=1.0))
    return result


def _resolve_projection(area: str, projection: str) -> str:
    proj = (projection or "auto").strip().lower()
    if proj != "auto":
        return proj
    area_lower = (area or "ea").strip().lower()
    if area_lower == "ea":
        return "lcc_ea"
    if area_lower == "ko":
        return "lcc_ko"
    return "equirectangular"


def _iter_tile_grid(
    lat_min: int,
    lat_max: int,
    lon_min: int,
    lon_max: int,
    tile_size: int,
) -> list[tuple[int, int, int, int]]:
    if tile_size <= 0:
        raise ValueError(f"tile_size must be positive, got {tile_size}")
    if lat_min >= lat_max or lon_min >= lon_max:
        raise ValueError(f"Invalid bounds: lat=[{lat_min}, {lat_max}], lon=[{lon_min}, {lon_max}]")

    cells: list[tuple[int, int, int, int]] = []
    lat = lat_min
    while lat < lat_max:
        next_lat = min(lat + tile_size, lat_max)
        lon = lon_min
        while lon < lon_max:
            next_lon = min(lon + tile_size, lon_max)
            cells.append((lat, next_lat, lon, next_lon))
            lon = next_lon
        lat = next_lat
    return cells


def slice_satellite_to_mercator_tiles(
    raw_img: Image.Image,
    *,
    area: str = "ea",
    lat_min: int = 20,
    lat_max: int = 50,
    lon_min: int = 100,
    lon_max: int = 150,
    tile_size: int = DEFAULT_TILE_SIZE_DEG,
    tile_width: int = 512,
    threshold: int = DEFAULT_CLOUD_THRESHOLD,
    projection: str = "auto",
    source_bounds: dict[str, float] | None = None,
    apply_cloud_mask: bool = True,
    strip_header: bool = True,
    remove_color_overlays: bool = True,
    skip_empty: bool = True,
) -> dict[str, Any]:
    """
    Reproject a raw GK2A satellite image onto Web Mercator 10°x10° RGBA cloud tiles
    matching the VIIRS VNP46A3 East Asia tile grid (default: lat 20..50, lon 100..150).

    Pipeline:
      1. Optionally strip KMA top title banner (e.g. 13px on 600x533 thumbnails)
         so LCC aspect ratio aligns accurately with map coordinates.
      2. Optionally remove colored coastlines/gridlines/labels via chroma inpainting.
      3. Reproject each 10°x10° Web Mercator tile using 2D bilinear interpolation.
      4. Apply smoothstep IR105 cloud alpha ramp.
    """
    proj = _resolve_projection(area, projection)
    src_bounds = source_bounds or (KO_BOUNDS if area.lower() == "ko" else EA_BOUNDS)

    work_img = strip_kma_header(raw_img, profile_name=proj) if strip_header else raw_img

    if apply_cloud_mask:
        if remove_color_overlays:
            src_gray = clean_kma_color_overlays(work_img)
        else:
            src_gray = np.array(work_img.convert("L"), dtype=np.float32)
        src_height, src_width = src_gray.shape
        src_rgba = None
    else:
        src_rgba = np.array(work_img.convert("RGBA"), dtype=np.uint8)
        src_height, src_width = src_rgba.shape[:2]
        src_gray = None

    cells = _iter_tile_grid(lat_min, lat_max, lon_min, lon_max, tile_size)
    tiles_out: list[dict[str, Any]] = []
    total_valid_pixels = 0
    total_cloud_pixels = 0

    for t_lat_min, t_lat_max, t_lon_min, t_lon_max in cells:
        tile_key = f"{t_lat_min}_{t_lon_min}"
        y_merc_min = _lat_to_merc(float(t_lat_min))
        y_merc_max = _lat_to_merc(float(t_lat_max))
        out_width = int(tile_width)
        out_height = max(
            1,
            int(round(out_width * (y_merc_max - y_merc_min) / math.radians(t_lon_max - t_lon_min))),
        )

        # Build Web Mercator sampling grid for this tile
        v_norm = np.linspace(0.0, 1.0, out_height, dtype=np.float64)
        merc_ys = y_merc_max - v_norm * (y_merc_max - y_merc_min)
        sample_lats = np.degrees(2.0 * np.arctan(np.exp(merc_ys)) - math.pi / 2.0)
        sample_lons = np.linspace(float(t_lon_min), float(t_lon_max), out_width, dtype=np.float64)

        lon_grid, lat_grid = np.meshgrid(sample_lons, sample_lats)

        if proj in _GK2A_LCC_PROFILES:
            src_x, src_y = latlon_to_gk2a_lcc_pixel(
                lat_grid,
                lon_grid,
                src_width=src_width,
                src_height=src_height,
                profile_name=proj,
            )
        elif proj == "equirectangular":
            src_x, src_y = latlon_to_equirectangular_pixel(
                lat_grid,
                lon_grid,
                src_width=src_width,
                src_height=src_height,
                source_bounds=src_bounds,
            )
        else:
            raise ValueError(f"Unsupported satellite projection: {proj!r}")

        if apply_cloud_mask and src_gray is not None:
            sampled, in_bounds = _bilinear_sample_2d(src_gray, src_x, src_y)
            valid_count = int(np.count_nonzero(in_bounds))
            rgba, cloud_mask = _gray_to_cloud_rgba(sampled, in_bounds, threshold=threshold)
            cloud_count = int(np.count_nonzero(cloud_mask))
            has_data = cloud_count > 0

            tile_img: Image.Image | None = None
            if has_data or not skip_empty:
                tile_img = Image.fromarray(rgba, mode="RGBA").filter(
                    ImageFilter.GaussianBlur(radius=0.8)
                )
        else:
            assert src_rgba is not None
            ix = np.rint(src_x).astype(np.int32)
            iy = np.rint(src_y).astype(np.int32)
            in_bounds = (ix >= 0) & (ix < src_width) & (iy >= 0) & (iy < src_height)
            valid_count = int(np.count_nonzero(in_bounds))
            ix_clipped = np.clip(ix, 0, src_width - 1)
            iy_clipped = np.clip(iy, 0, src_height - 1)

            rgba = np.zeros((out_height, out_width, 4), dtype=np.uint8)
            sampled_rgba = src_rgba[iy_clipped, ix_clipped]
            rgba[in_bounds] = sampled_rgba[in_bounds]
            cloud_mask = in_bounds & (rgba[..., 3] > 0)
            cloud_count = int(np.count_nonzero(cloud_mask))
            has_data = cloud_count > 0
            tile_img = Image.fromarray(rgba, mode="RGBA") if (has_data or not skip_empty) else None

        total_valid_pixels += valid_count
        total_cloud_pixels += cloud_count
        tile_cloud_pct = round((cloud_count / valid_count) * 100.0, 2) if valid_count > 0 else 0.0

        tiles_out.append(
            {
                "tileKey": tile_key,
                "latMin": t_lat_min,
                "latMax": t_lat_max,
                "lonMin": t_lon_min,
                "lonMax": t_lon_max,
                "bounds": [t_lat_min, t_lat_max, t_lon_min, t_lon_max],
                "hasData": has_data,
                "width": out_width,
                "height": out_height,
                "cloudCoveragePct": tile_cloud_pct,
                "image": tile_img,
            }
        )

    overall_cloud_pct = (
        round((total_cloud_pixels / total_valid_pixels) * 100.0, 2)
        if total_valid_pixels > 0
        else 0.0
    )
    clear_sky_ratio = round(max(0.0, 1.0 - overall_cloud_pct / 100.0), 4)

    return {
        "area": area.lower(),
        "projection": proj,
        "tileSizeDeg": tile_size,
        "bounds": {
            "south": float(lat_min),
            "north": float(lat_max),
            "west": float(lon_min),
            "east": float(lon_max),
        },
        "cloudCoveragePct": overall_cloud_pct,
        "clearSkyRatio": clear_sky_ratio,
        "tiles": tiles_out,
    }


def generate_mock_satellite_image(
    area: str = "ko",
    timestamp: datetime | None = None,
    seed: int | None = None,
) -> Image.Image:
    """
    API 키가 없거나 테스트 시 사용할 시뮬레이션 구름 레이어 생성.
    timestamp 또는 seed를 바탕으로 구름 위치를 미세 변위시켜 프레임 갱신을 육안 및 데이터로 확인 가능.
    """
    w, h = 1024, 1024
    if seed is not None:
        np.random.seed(seed)
    elif timestamp is not None:
        # 시간 기반 시드 & 위상 변위
        t_seed = int(timestamp.timestamp()) // 600
        np.random.seed(t_seed % 1000000)
    else:
        np.random.seed(42)

    phase = (timestamp.minute / 60.0) if timestamp else 0.0
    y, x = np.ogrid[:h, :w]
    cloud_belt = np.sin((x * 0.005 + y * 0.007 + phase) * math.pi) * 0.5 + 0.5
    cloud_blobs = np.sin(x * 0.02 + phase) * np.cos(y * 0.02 - phase) * 0.3

    combined = np.clip(cloud_belt * 0.7 + cloud_blobs * 0.3, 0.0, 1.0)
    raw_gray = (combined * 255).astype(np.uint8)
    raw_img = Image.fromarray(raw_gray, "L").filter(ImageFilter.GaussianBlur(radius=30))

    return process_cloud_mask(raw_img, threshold=110)
