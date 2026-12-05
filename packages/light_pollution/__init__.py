"""
Light pollution crawler, raster tile processor, and manual batch package.
Import submodules directly (crawler, processor, batch) to avoid eager heavy
dependencies (numpy/PIL) when only lightweight utilities are needed.
"""

from .crawler import (
    download_world_light_pollution_png,
    find_world_map_url_in_html,
    inspect_png_header,
    is_borderless_fullres_world_filename,
    resolve_world_map_url,
)

__all__ = [
    "download_world_light_pollution_png",
    "find_world_map_url_in_html",
    "inspect_png_header",
    "is_borderless_fullres_world_filename",
    "resolve_world_map_url",
]
