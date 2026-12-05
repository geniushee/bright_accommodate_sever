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
def get_kma_api_endpoint() -> str:
    return get_required_env("KMA_API_ENDPOINT")


def get_kma_repo_base_url() -> str:
    return get_required_env("KMA_REPO_BASE_URL").rstrip("/")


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
    return get_env("LP_TILE_PREFIX", "tiles").strip("/")


# NASA Black Marble H5
def get_nasa_h5_filename() -> str:
    return get_required_env("NASA_H5_FILENAME")


def get_nasa_image_key() -> str:
    return get_env("NASA_IMAGE_KEY", "nasa/nasa_viirs_2025_korea.png").lstrip("/")


def get_nasa_meta_key() -> str:
    return get_env("NASA_META_KEY", "nasa/nasa_viirs_2025_korea_meta.json").lstrip("/")


# Stays
def get_stays_object_key() -> str:
    return get_env("STAYS_OBJECT_KEY", "stays/bortle5_stays_100.json").lstrip("/")


def get_stays_target_limit() -> int:
    return get_env_int("STAYS_TARGET_LIMIT", 100)


# Staging
def get_staging_dir() -> str:
    return get_env("STAGING_DIR", "/tmp/starlight_staging")
