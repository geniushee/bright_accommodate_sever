"""
Satellite imagery processing and storage package for Starlight Stay.
"""

from .processor import (
    KO_BOUNDS,
    EA_BOUNDS,
    EAST_ASIA_TILE_BOUNDS,
    process_cloud_mask,
    generate_mock_satellite_image,
    slice_satellite_to_mercator_tiles,
)
from .storage import (
    SatelliteStorage,
    format_utc_iso,
    parse_utc_iso,
)
from .collector import (
    generate_mock_frame,
    publish_frame,
)
from .batch import (
    fetch_gk2a_raw_frame,
    tile_and_publish_gk2a_frame,
    run_satellite_batch,
    run_satellite_backfill,
)

__all__ = [
    "KO_BOUNDS",
    "EA_BOUNDS",
    "EAST_ASIA_TILE_BOUNDS",
    "process_cloud_mask",
    "generate_mock_satellite_image",
    "slice_satellite_to_mercator_tiles",
    "SatelliteStorage",
    "format_utc_iso",
    "parse_utc_iso",
    "generate_mock_frame",
    "publish_frame",
    "fetch_gk2a_raw_frame",
    "tile_and_publish_gk2a_frame",
    "run_satellite_batch",
    "run_satellite_backfill",
]
