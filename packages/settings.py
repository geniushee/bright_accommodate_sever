"""
Centralized environment-driven configuration for Starlight Stay backend.
All external URLs, dataset defaults, object keys, and operational tuning knobs
are loaded from environment variables rather than hardcoded in business logic.
"""

from __future__ import annotations

import os


def get_env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def get_required_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Required environment variable {name!r} is not set.")
    return val


def get_env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


# HTTP
def get_http_user_agent() -> str:
    return get_env("HTTP_USER_AGENT", "StarlightStay-Batch/1.0")


# KMA Satellite (GK2A)
def get_kma_service_key() -> str:
    return get_env("KMA_SERVICE_KEY", "")


def get_kma_api_endpoint() -> str:
    return get_required_env("KMA_API_ENDPOINT")


def get_kma_repo_base_url() -> str:
    return get_required_env("KMA_REPO_BASE_URL").rstrip("/")


def get_gk2a_default_area() -> str:
    return get_env("GK2A_DEFAULT_AREA", "ea").lower()


def get_gk2a_data_type() -> str:
    return get_env("GK2A_DATA_TYPE", "ir105").lower()


def get_gk2a_namespace() -> str:
    return get_env("GK2A_NAMESPACE", "cloud").strip("/")


def get_gk2a_tile_size() -> int:
    return get_env_int("GK2A_TILE_SIZE", 10)


def get_gk2a_tile_bounds() -> tuple[int, int, int, int]:
    """
    Default geographic bounds for GK2A service tiling.
    Matches VIIRS VNP46A3 East Asia bounds (lat 20..50, lon 100..150) by default.
    """
    v_lat_min, v_lat_max, v_lon_min, v_lon_max = get_vnp46a3_bounds()
    return (
        get_env_int("GK2A_TILE_LAT_MIN", v_lat_min),
        get_env_int("GK2A_TILE_LAT_MAX", v_lat_max),
        get_env_int("GK2A_TILE_LON_MIN", v_lon_min),
        get_env_int("GK2A_TILE_LON_MAX", v_lon_max),
    )


def get_gk2a_tile_width() -> int:
    return get_env_int("GK2A_TILE_WIDTH", 512)


# TourAPI (KorService2)
def get_tour_api_base_url() -> str:
    return get_required_env("TOUR_API_BASE_URL").rstrip("/")


# Light Pollution Atlas (djlorenz)
def get_lp_atlas_index_url() -> str:
    return get_required_env("LP_ATLAS_INDEX_URL")


def get_lp_default_year() -> int:
    return get_env_int("LP_DEFAULT_YEAR", 2025)


def get_lp_tile_size() -> int:
    return get_env_int("LP_TILE_SIZE", 10)


def get_lp_bounds() -> tuple[int, int, int, int]:
    return (
        get_env_int("LP_LAT_MIN", -65),
        get_env_int("LP_LAT_MAX", 75),
        get_env_int("LP_LON_MIN", -180),
        get_env_int("LP_LON_MAX", 180),
    )


def get_lp_tile_prefix() -> str:
    return get_env("LP_TILE_PREFIX", "lightpollution").strip("/")


# NASA Black Marble H5
def get_nasa_h5_filename() -> str:
    return get_required_env("NASA_H5_FILENAME")


def get_nasa_image_key() -> str:
    return get_env("NASA_IMAGE_KEY", "viirs/202501_tile_030_120.png").lstrip("/")


def get_nasa_meta_key() -> str:
    return get_env("NASA_META_KEY", "viirs/202501_meta.json").lstrip("/")


# NASA LAADS DAAC API v2 (VNP46A3)
def get_laads_api_base_url() -> str:
    return get_required_env("LAADS_API_BASE_URL").rstrip("/")


def get_laads_api_token() -> str:
    token = (
        get_env("NASA_EARTHDATA_TOKEN")
        or get_env("LAADS_API_TOKEN")
        or get_env("EARTHDATA_TOKEN")
    )
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        raise RuntimeError(
            "Required environment variable 'NASA_EARTHDATA_TOKEN' "
            "(or 'LAADS_API_TOKEN' / 'EARTHDATA_TOKEN') is not set."
        )
    return token


def get_vnp46a3_product() -> str:
    return get_env("VNP46A3_PRODUCT", "VNP46A3")


def get_vnp46a3_archive_set() -> str:
    return get_env("VNP46A3_ARCHIVE_SET", "5200")


def get_vnp46a3_default_year() -> int:
    return get_env_int("VNP46A3_DEFAULT_YEAR", 2025)


def get_vnp46a3_default_month() -> int | None:
    raw = get_env("VNP46A3_DEFAULT_MONTH")
    return int(raw) if raw else None


def get_vnp46a3_bounds() -> tuple[int, int, int, int]:
    """Default geographic bounds for VNP46A3 collection (East Asia: lat 20..50, lon 100..150)."""
    return (
        get_env_int("VNP46A3_LAT_MIN", 20),
        get_env_int("VNP46A3_LAT_MAX", 50),
        get_env_int("VNP46A3_LON_MIN", 100),
        get_env_int("VNP46A3_LON_MAX", 150),
    )


def get_vnp46a3_raw_prefix() -> str:
    return get_env("VNP46A3_RAW_PREFIX", "viirs").strip("/")


# Stays
def get_stays_object_key() -> str:
    return get_env("STAYS_OBJECT_KEY", "stays/bortle5_stays_100.json").lstrip("/")


def get_stays_target_limit() -> int:
    """Maximum stays to publish (0 means unlimited / all stays)."""
    return get_env_int("STAYS_TARGET_LIMIT", 0)


def get_stays_max_bortle() -> int:
    """Maximum Bortle class to include during collection (9 = all classes 1..9)."""
    return max(1, min(9, get_env_int("STAYS_MAX_BORTLE", 9)))


def get_stays_area_codes() -> list[int]:
    """Optional comma-separated TourAPI areaCode filter; empty list means all nationwide areas."""
    raw = get_env("STAYS_AREA_CODES", "")
    if not raw:
        return []
    codes: list[int] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            codes.append(int(cleaned))
    return codes


def get_naver_map_app_name() -> str:
    return get_env("NAVER_MAP_APP_NAME", "com.starlightstay")


# Staging
def get_staging_dir() -> str:
    return get_env("STAGING_DIR", "/tmp/starlight_staging")
