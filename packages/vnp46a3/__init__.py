"""
NASA LAADS DAAC API v2 client and manual batch collector for VNP46A3
(VIIRS/NPP Lunar BRDF-Adjusted Nighttime Lights Monthly L3 Global 15 arc-second Grid).
"""

from .batch import (
    discover_vnp46a3_granules,
    download_vnp46a3_granules,
    run_vnp46a3_batch,
)
from .client import (
    DEFAULT_REGION,
    HDF5_SIGNATURE,
    REGION_PRESETS,
    bounds_to_tiles,
    build_details_url,
    build_temporal_range,
    download_vnp46a3_file,
    format_laads_bbox,
    parse_vnp46_filename,
    resolve_region_bounds,
    search_vnp46a3_files,
    tile_to_bounds,
)

__all__ = [
    "DEFAULT_REGION",
    "HDF5_SIGNATURE",
    "REGION_PRESETS",
    "bounds_to_tiles",
    "build_details_url",
    "build_temporal_range",
    "discover_vnp46a3_granules",
    "download_vnp46a3_file",
    "download_vnp46a3_granules",
    "format_laads_bbox",
    "parse_vnp46_filename",
    "resolve_region_bounds",
    "run_vnp46a3_batch",
    "search_vnp46a3_files",
    "tile_to_bounds",
]
