"""
Collector and publisher module separating frame acquisition from storage/publishing.
Designed so that both mock generation and real KMA fetchers can plug into the
exact same publishing pipeline. Real acquisition failures raise exceptions
rather than silently writing mock data to production storage.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from PIL import Image

from .processor import (
    KO_BOUNDS,
    EA_BOUNDS,
    generate_mock_satellite_image,
    process_cloud_mask,
)
from .storage import SatelliteStorage, format_utc_iso


def generate_mock_frame(
    observed_at: datetime | None = None,
    area: str = "ko",
) -> tuple[Image.Image, datetime]:
    """
    Generates a synthetic mock cloud frame for testing.
    Observation time defaults to current UTC time slot (rounded to 10 min).
    """
    if observed_at is None:
        now = datetime.now(timezone.utc)
        base_minute = (now.minute // 10) * 10
        observed_at = now.replace(minute=base_minute, second=0, microsecond=0)
    elif observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=timezone.utc)
    else:
        observed_at = observed_at.astimezone(timezone.utc)

    img = generate_mock_satellite_image(area=area, timestamp=observed_at)
    return img, observed_at


def fetch_kma_frame(
    service_key: str,
    area: str = "ko",
    data_type: str = "ir105",
) -> tuple[bytes, Image.Image, datetime]:
    """
    Acquires real satellite imagery from KMA (GK2A).
    Raises RuntimeError on failure. Never silently substitutes mock data into production.
    """
    # Import logic on-demand if called
    import io
    from .kma_client import fetch_gk2a_image_data

    raw_bytes, obs_dt, source_url = fetch_gk2a_image_data(
        service_key=service_key,
        area=area,
        data_type=data_type,
    )
    raw_img = Image.open(io.BytesIO(raw_bytes))
    processed_img = process_cloud_mask(raw_img)
    return raw_bytes, processed_img, obs_dt


def publish_frame(
    storage: SatelliteStorage,
    img: Image.Image,
    observed_at: datetime,
    is_mock: bool,
    sub_namespace: str = "cloud",
    bounds: dict | None = None,
    raw_bytes: bytes | None = None,
    tile_x: str | int | None = None,
    tile_y: str | int | None = None,
) -> dict[str, Any]:
    """
    Unified publishing step:
      1. Optionally saves raw bytes to raw/<sub_namespace>/YYYYMMDD/HHMM.png
      2. Saves processed image to public/<sub_namespace>/YYYYMMDD/HHMM.png (or tiled)
      3. Updates manifest public/<sub_namespace>/manifests/YYYYMMDD.json
      4. Updates latest_meta.json public/<sub_namespace>/latest_meta.json
    """
    if bounds is None:
        bounds = KO_BOUNDS if any(tok in sub_namespace for tok in ("ko", "cloud", "satellite")) else EA_BOUNDS

    raw_path = None
    if raw_bytes is not None:
        raw_path = storage.save_raw_frame(
            raw_bytes=raw_bytes,
            observed_at=observed_at,
            sub_namespace=sub_namespace,
        )

    res = storage.save_public_frame(
        img=img,
        observed_at=observed_at,
        sub_namespace=sub_namespace,
        bounds=bounds,
        is_mock=is_mock,
        tile_x=tile_x,
        tile_y=tile_y,
    )

    if raw_path:
        res["rawPath"] = str(raw_path)

    return res
