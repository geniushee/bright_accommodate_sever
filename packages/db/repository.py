"""
Idempotent PostgreSQL UPSERT repository for map image datasets, assets, and metrics.
Compatible with both SQLAlchemy 1.4 (Airflow) and SQLAlchemy 2.0 (FastAPI).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from .database import is_app_db_configured, session_scope
from .models import (
    ImageDataset,
    LpTileMetric,
    MapImageAsset,
    SatelliteCloudMetric,
    ViirsOverlayMetric,
)

logger = logging.getLogger(__name__)


def _parse_iso_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _kb_to_bytes(size_kb: Any) -> int | None:
    if size_kb is None:
        return None
    try:
        return max(0, int(round(float(size_kb) * 1024)))
    except (TypeError, ValueError):
        return None


def _get_or_create_dataset(
    session: Session,
    *,
    layer_type: str,
    namespace: str,
    source_name: str,
    reference_year: int | None = None,
    source_url: str | None = None,
    raw_object_key: str | None = None,
    ppd: float | None = None,
    tile_size_deg: int | None = None,
    activate: bool = True,
) -> ImageDataset:
    stmt = select(ImageDataset).where(
        ImageDataset.layer_type == layer_type,
        ImageDataset.namespace == namespace,
        ImageDataset.source_name == source_name,
    )
    if reference_year is None:
        stmt = stmt.where(ImageDataset.reference_year.is_(None))
    else:
        stmt = stmt.where(ImageDataset.reference_year == reference_year)

    if source_url is not None and layer_type == "NASA_VIIRS":
        stmt = stmt.where(ImageDataset.source_url == source_url)

    dataset = session.execute(stmt.order_by(ImageDataset.id.desc())).scalars().first()

    if activate:
        session.execute(
            update(ImageDataset)
            .where(
                ImageDataset.layer_type == layer_type,
                ImageDataset.namespace == namespace,
                ImageDataset.is_active.is_(True),
            )
            .values(is_active=False)
        )

    if dataset is None:
        dataset = ImageDataset(
            layer_type=layer_type,
            namespace=namespace,
            reference_year=reference_year,
            source_name=source_name,
            source_url=source_url,
            raw_object_key=raw_object_key,
            ppd=ppd,
            tile_size_deg=tile_size_deg,
            is_active=activate,
        )
        session.add(dataset)
        session.flush()
    else:
        if source_url is not None:
            dataset.source_url = source_url
        if raw_object_key is not None:
            dataset.raw_object_key = raw_object_key
        if ppd is not None:
            dataset.ppd = ppd
        if tile_size_deg is not None:
            dataset.tile_size_deg = tile_size_deg
        if activate:
            dataset.is_active = True
        session.flush()

    return dataset


def _upsert_asset(
    session: Session,
    *,
    dataset_id: int,
    layer_type: str,
    asset_key: str,
    has_data: bool,
    object_key: str | None,
    raw_object_key: str | None,
    south: float,
    north: float,
    west: float,
    east: float,
    width: int | None = None,
    height: int | None = None,
    size_bytes: int | None = None,
    content_type: str = "image/png",
    etag: str | None = None,
    observed_at: datetime | None = None,
    is_mock: bool = False,
) -> int:
    now_utc = datetime.now(timezone.utc)
    stmt = (
        pg_insert(MapImageAsset)
        .values(
            dataset_id=dataset_id,
            layer_type=layer_type,
            asset_key=asset_key,
            has_data=has_data,
            object_key=object_key,
            raw_object_key=raw_object_key,
            south=float(south),
            north=float(north),
            west=float(west),
            east=float(east),
            width=width,
            height=height,
            size_bytes=size_bytes,
            content_type=content_type,
            etag=etag,
            observed_at=observed_at,
            is_mock=is_mock,
            updated_at=now_utc,
        )
        .on_conflict_do_update(
            constraint="uq_assets_dataset_key",
            set_={
                "has_data": has_data,
                "object_key": object_key,
                "raw_object_key": raw_object_key,
                "south": float(south),
                "north": float(north),
                "west": float(west),
                "east": float(east),
                "width": width,
                "height": height,
                "size_bytes": size_bytes,
                "content_type": content_type,
                "etag": etag,
                "observed_at": observed_at,
                "is_mock": is_mock,
                "updated_at": now_utc,
            },
        )
        .returning(MapImageAsset.id)
    )
    return int(session.execute(stmt).scalar_one())


def sync_light_pollution_manifest(
    session: Session,
    manifest: dict[str, Any],
    *,
    tile_prefix: str = "lightpollution",
    raw_object_key: str | None = None,
    namespace: str = "production",
    activate: bool = True,
) -> dict[str, Any]:
    year = int(manifest.get("year") or 2025)
    prefix = tile_prefix.strip("/")
    dataset = _get_or_create_dataset(
        session,
        layer_type="LIGHT_POLLUTION",
        namespace=namespace,
        source_name="djlorenz_atlas",
        reference_year=year,
        source_url=manifest.get("source"),
        raw_object_key=raw_object_key,
        ppd=float(manifest["ppd"]) if manifest.get("ppd") is not None else None,
        tile_size_deg=int(manifest.get("tileSizeDeg") or 10),
        activate=activate,
    )

    tiles = manifest.get("tiles") or {}
    upserted = 0
    for tile_key, info in tiles.items():
        bounds = info.get("bounds") or [0, 0, 0, 0]
        south, north, west, east = float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])
        has_data = bool(info.get("hasData"))
        filename = info.get("file")
        object_key = f"{prefix}/{filename}" if (has_data and filename) else None

        asset_id = _upsert_asset(
            session,
            dataset_id=dataset.id,
            layer_type="LIGHT_POLLUTION",
            asset_key=str(tile_key),
            has_data=has_data,
            object_key=object_key,
            raw_object_key=raw_object_key,
            south=south,
            north=north,
            west=west,
            east=east,
            width=int(info["width"]) if info.get("width") is not None else None,
            height=int(info["height"]) if info.get("height") is not None else None,
            size_bytes=_kb_to_bytes(info.get("sizeKb")),
        )

        metrics = info.get("metrics") or {}
        try:
            parts = str(tile_key).split("_")
            grid_lat, grid_lon = int(parts[0]), int(parts[1])
        except (IndexError, ValueError):
            grid_lat, grid_lon = int(south), int(west)

        metric_stmt = (
            pg_insert(LpTileMetric)
            .values(
                asset_id=asset_id,
                tile_key=str(tile_key),
                grid_lat=grid_lat,
                grid_lon=grid_lon,
                min_bortle=metrics.get("minBortle"),
                max_bortle=metrics.get("maxBortle"),
                avg_bortle=metrics.get("avgBortle"),
                dark_sky_ratio=metrics.get("darkSkyRatio"),
                dark_category=metrics.get("darkCategory"),
                bortle_histogram=metrics.get("bortleHistogram"),
            )
            .on_conflict_do_update(
                index_elements=["asset_id"],
                set_={
                    "tile_key": str(tile_key),
                    "grid_lat": grid_lat,
                    "grid_lon": grid_lon,
                    "min_bortle": metrics.get("minBortle"),
                    "max_bortle": metrics.get("maxBortle"),
                    "avg_bortle": metrics.get("avgBortle"),
                    "dark_sky_ratio": metrics.get("darkSkyRatio"),
                    "dark_category": metrics.get("darkCategory"),
                    "bortle_histogram": metrics.get("bortleHistogram"),
                },
            )
        )
        session.execute(metric_stmt)
        upserted += 1

    return {"datasetId": int(dataset.id), "upsertedAssets": upserted, "layerType": "LIGHT_POLLUTION"}


def sync_vnp46a3_manifest(
    session: Session,
    manifest: dict[str, Any],
    *,
    public_prefix: str = "nasa/vnp46a3",
    raw_prefix: str = "nasa/vnp46a3",
    namespace: str = "production",
    activate: bool = True,
) -> dict[str, Any]:
    period = str(manifest.get("period") or "latest").strip()
    m = re.match(r"(\d{4})", period)
    ref_year = int(m.group(1)) if m else None

    obs_dt: datetime | None = None
    m_ym = re.fullmatch(r"(\d{4})-(\d{2})", period)
    if m_ym:
        obs_dt = datetime(int(m_ym.group(1)), int(m_ym.group(2)), 1, tzinfo=timezone.utc)
    else:
        obs_dt = _parse_iso_dt(manifest.get("updatedAt"))

    product_code = str(manifest.get("product") or "VNP46A3")
    dataset = _get_or_create_dataset(
        session,
        layer_type="NASA_VIIRS",
        namespace=namespace,
        source_name="nasa_black_marble_vnp46a3",
        reference_year=ref_year,
        source_url=period,
        tile_size_deg=int(manifest.get("tileSizeDeg") or 10),
        activate=activate,
    )

    pub_prefix = public_prefix.strip("/")
    r_prefix = raw_prefix.strip("/")
    tiles = manifest.get("tiles") or {}
    upserted = 0

    for tile_key, info in tiles.items():
        bounds = info.get("bounds") or [0, 0, 0, 0]
        south, north, west, east = float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])
        has_data = bool(info.get("hasData"))
        filename = info.get("file")
        object_key = f"{pub_prefix}/{period}/{filename}" if (has_data and filename) else None
        granule = str(info.get("granule") or tile_key)
        raw_key = info.get("rawKey") or (f"{r_prefix}/{ref_year}/{granule}" if ref_year else None)

        asset_id = _upsert_asset(
            session,
            dataset_id=dataset.id,
            layer_type="NASA_VIIRS",
            asset_key=f"{period}_{tile_key}",
            has_data=has_data,
            object_key=object_key,
            raw_object_key=raw_key,
            south=south,
            north=north,
            west=west,
            east=east,
            width=int(info["width"]) if info.get("width") is not None else None,
            height=int(info["height"]) if info.get("height") is not None else None,
            size_bytes=_kb_to_bytes(info.get("sizeKb")),
            observed_at=obs_dt,
        )

        metrics = info.get("metrics") or {}
        metric_stmt = (
            pg_insert(ViirsOverlayMetric)
            .values(
                asset_id=asset_id,
                product_code=product_code,
                granule_id=granule,
                composite_type=info.get("dataset"),
                mean_radiance=metrics.get("meanRadiance"),
                p95_radiance=metrics.get("p95Radiance"),
                glow_pixel_ratio=metrics.get("glowPixelRatio"),
            )
            .on_conflict_do_update(
                index_elements=["asset_id"],
                set_={
                    "product_code": product_code,
                    "granule_id": granule,
                    "composite_type": info.get("dataset"),
                    "mean_radiance": metrics.get("meanRadiance"),
                    "p95_radiance": metrics.get("p95Radiance"),
                    "glow_pixel_ratio": metrics.get("glowPixelRatio"),
                },
            )
        )
        session.execute(metric_stmt)
        upserted += 1

    return {"datasetId": int(dataset.id), "upsertedAssets": upserted, "layerType": "NASA_VIIRS", "period": period}


def sync_vnp46a4_meta(
    session: Session,
    meta: dict[str, Any],
    *,
    object_key: str,
    raw_object_key: str | None = None,
    namespace: str = "production",
    activate: bool = True,
) -> dict[str, Any]:
    granule = str(meta.get("granule") or "VNP46A4")
    m = re.search(r"A(\d{4})", granule)
    ref_year = int(m.group(1)) if m else 2025
    bounds = meta.get("bounds") or {"south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0}

    dataset = _get_or_create_dataset(
        session,
        layer_type="NASA_VIIRS",
        namespace=namespace,
        source_name="nasa_black_marble_vnp46a4",
        reference_year=ref_year,
        source_url=granule,
        raw_object_key=raw_object_key,
        activate=activate,
    )

    asset_id = _upsert_asset(
        session,
        dataset_id=dataset.id,
        layer_type="NASA_VIIRS",
        asset_key=granule,
        has_data=True,
        object_key=object_key,
        raw_object_key=raw_object_key,
        south=float(bounds["south"]),
        north=float(bounds["north"]),
        west=float(bounds["west"]),
        east=float(bounds["east"]),
        width=int(meta["width"]) if meta.get("width") is not None else None,
        height=int(meta["height"]) if meta.get("height") is not None else None,
        size_bytes=_kb_to_bytes(meta.get("fileSizeKb")),
    )

    metrics = meta.get("metrics") or {}
    metric_stmt = (
        pg_insert(ViirsOverlayMetric)
        .values(
            asset_id=asset_id,
            product_code=str(meta.get("product") or "VNP46A4"),
            granule_id=granule,
            composite_type=meta.get("compositeType") or "NearNadir_Composite_Snow_Free",
            mean_radiance=metrics.get("meanRadiance"),
            p95_radiance=metrics.get("p95Radiance"),
            glow_pixel_ratio=metrics.get("glowPixelRatio"),
        )
        .on_conflict_do_update(
            index_elements=["asset_id"],
            set_={
                "product_code": str(meta.get("product") or "VNP46A4"),
                "granule_id": granule,
                "composite_type": meta.get("compositeType") or "NearNadir_Composite_Snow_Free",
                "mean_radiance": metrics.get("meanRadiance"),
                "p95_radiance": metrics.get("p95Radiance"),
                "glow_pixel_ratio": metrics.get("glowPixelRatio"),
            },
        )
    )
    session.execute(metric_stmt)
    return {"datasetId": int(dataset.id), "upsertedAssets": 1, "layerType": "NASA_VIIRS"}


def sync_satellite_tiled_frame(
    session: Session,
    frame_manifest: dict[str, Any],
    *,
    sub_namespace: str = "cloud",
    namespace: str | None = None,
) -> dict[str, Any]:
    is_mock = bool(frame_manifest.get("isMock", False))
    resolved_ns = namespace or ("test" if is_mock or sub_namespace.startswith("test/") else "production")
    obs_dt = _parse_iso_dt(frame_manifest.get("observedAt"))
    if obs_dt is None:
        raise ValueError("frame_manifest.observedAt is required for satellite DB sync.")

    area = str(frame_manifest.get("area") or "ea").lower()
    data_type = str(frame_manifest.get("dataType") or "ir105").upper()
    raw_key = frame_manifest.get("rawKey")
    tile_size_deg = int(frame_manifest.get("tileSizeDeg") or 10)
    ns_prefix = sub_namespace.strip("/")
    date_dir = obs_dt.strftime("%Y%m%d")
    hhmm = obs_dt.strftime("%H%M")

    dataset = _get_or_create_dataset(
        session,
        layer_type="SATELLITE_CLOUD",
        namespace=resolved_ns,
        source_name="kma_gk2a",
        reference_year=None,
        tile_size_deg=tile_size_deg,
        activate=True,
    )

    tiles = frame_manifest.get("tiles") or {}
    upserted = 0

    for tile_key, info in tiles.items():
        bounds = info.get("bounds") or [0, 0, 0, 0]
        south, north, west, east = float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3])
        has_data = bool(info.get("hasData"))
        filename = info.get("file")
        object_key = f"{ns_prefix}/{date_dir}/{filename}" if (has_data and filename) else None

        cloud_pct = info.get("cloudCoveragePct")
        cloud_pct_val = max(0.0, min(100.0, float(cloud_pct))) if cloud_pct is not None else None
        clear_ratio_val = round(1.0 - (cloud_pct_val / 100.0), 4) if cloud_pct_val is not None else None

        asset_id = _upsert_asset(
            session,
            dataset_id=dataset.id,
            layer_type="SATELLITE_CLOUD",
            asset_key=f"{date_dir}_{hhmm}_{tile_key}",
            has_data=has_data,
            object_key=object_key,
            raw_object_key=raw_key,
            south=south,
            north=north,
            west=west,
            east=east,
            width=int(info["width"]) if info.get("width") is not None else None,
            height=int(info["height"]) if info.get("height") is not None else None,
            size_bytes=_kb_to_bytes(info.get("sizeKb")),
            observed_at=obs_dt,
            is_mock=is_mock,
        )

        metric_stmt = (
            pg_insert(SatelliteCloudMetric)
            .values(
                asset_id=asset_id,
                satellite_name="GK2A",
                channel=data_type,
                area_code=area,
                cloud_coverage_pct=cloud_pct_val,
                clear_sky_ratio=clear_ratio_val,
                regional_cloud_stats={"tileKey": str(tile_key), "frameCloudPct": frame_manifest.get("cloudCoveragePct")},
            )
            .on_conflict_do_update(
                index_elements=["asset_id"],
                set_={
                    "satellite_name": "GK2A",
                    "channel": data_type,
                    "area_code": area,
                    "cloud_coverage_pct": cloud_pct_val,
                    "clear_sky_ratio": clear_ratio_val,
                    "regional_cloud_stats": {
                        "tileKey": str(tile_key),
                        "frameCloudPct": frame_manifest.get("cloudCoveragePct"),
                    },
                },
            )
        )
        session.execute(metric_stmt)
        upserted += 1

    return {
        "datasetId": int(dataset.id),
        "upsertedAssets": upserted,
        "layerType": "SATELLITE_CLOUD",
        "observedAt": obs_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def try_sync_to_db(sync_fn: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any) -> dict[str, Any]:
    """
    Execute a DB sync helper inside a managed transaction if DB env vars are configured.
    Returns status metadata without crashing batch uploads in DB-less test environments.
    """
    if not is_app_db_configured():
        return {"synced": False, "reason": "db_not_configured"}
    try:
        with session_scope() as session:
            result = sync_fn(session, *args, **kwargs)
        return {"synced": True, **result}
    except Exception as exc:
        logger.warning("RDB sync skipped due to error: %s", exc)
        return {"synced": False, "reason": str(exc)}
