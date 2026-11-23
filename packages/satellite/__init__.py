"""
Satellite imagery processing and storage package for Starlight Stay.
"""

from .processor import (
    KO_BOUNDS,
    EA_BOUNDS,
    process_cloud_mask,
    generate_mock_satellite_image,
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

__all__ = [
    "KO_BOUNDS",
    "EA_BOUNDS",
    "process_cloud_mask",
    "generate_mock_satellite_image",
    "SatelliteStorage",
    "format_utc_iso",
    "parse_utc_iso",
    "generate_mock_frame",
    "publish_frame",
]
