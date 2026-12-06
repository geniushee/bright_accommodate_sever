"""
Cached RDB-backed map image asset endpoints (Step 3 of docs/image_metadata_rdb_design.md).
- GET  /api/assets/light-pollution/tiles
- GET  /api/assets/viirs/latest
- GET  /api/assets/satellite/latest
- GET  /api/assets/satellite/frames
- POST /api/assets/cache/invalidate
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.cache import asset_cache
from db import (
    ImageDataset,
    LpTileMetric,
    MapImageAsset,
    SatelliteCloudMetric,
    ViirsOverlayMetric,
    session_scope,
)
from storage import StorageBackend

TTL_STATIC_LAYER_SEC = 3600      # 1 hour for light pollution & VIIRS
TTL_SATELLITE_LIVE_SEC = 30      # 30 seconds for live satellite queries
TTL_SATELLITE_PAST_SEC = 600     # 10 minutes for historical satellite queries


def _fmt_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ISO-8601 timestamp: {value}") from exc
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _apply_bbox_filter(
    stmt: Any,
    south: float | None,
    north: float | None,
    west: float | None,
    east: float | None,
) -> Any:
    if south is not None:
        stmt = stmt.where(MapImageAsset.north >= south)
    if north is not None:
        stmt = stmt.where(MapImageAsset.south <= north)
    if west is not None:
        stmt = stmt.where(MapImageAsset.east >= west)
    if east is not None:
        stmt = stmt.where(MapImageAsset.west <= east)
    return stmt


def create_assets_router(storage_backend: StorageBackend) -> APIRouter:
    router = APIRouter(prefix="/api/assets", tags=["assets"])

    def _compose_url(object_key: str | None) -> str | None:
        if not object_key:
            return None
        return storage_backend.public_url(object_key)

    @router.get("/light-pollution/tiles")
    def get_light_pollution_tiles(
        response: Response,
        south: float | None = Query(None, ge=-90, le=90),
        north: float | None = Query(None, ge=-90, le=90),
        west: float | None = Query(None, ge=-180, le=180),
        east: float | None = Query(None, ge=-180, le=180),
        max_bortle: int | None = Query(None, ge=1, le=9),
        dark_category: str | None = Query(None),
        year: int | None = Query(None),
        namespace: str = Query("production"),
        include_empty: bool = Query(False),
    ) -> dict[str, Any]:
        cache_key = (
            f"lp:tiles:{namespace}:{year}:{south}:{north}:{west}:{east}:"
            f"{max_bortle}:{dark_category}:{include_empty}"
        )
        response.headers["Cache-Control"] = "public, max-age=300"
        cached = asset_cache.get(cache_key)
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return cached

        with session_scope() as session:
            ds_stmt = select(ImageDataset).where(
                ImageDataset.layer_type == "LIGHT_POLLUTION",
                ImageDataset.namespace == namespace,
            )
            if year is not None:
                ds_stmt = ds_stmt.where(ImageDataset.reference_year == year)
            else:
                ds_stmt = ds_stmt.where(ImageDataset.is_active.is_(True))

            dataset = session.execute(ds_stmt.order_by(ImageDataset.id.desc())).scalars().first()
            if dataset is None:
                raise HTTPException(status_code=404, detail="Active light pollution dataset not found.")

            stmt = (
                select(MapImageAsset)
                .options(joinedload(MapImageAsset.lp_metrics))
                .outerjoin(LpTileMetric, LpTileMetric.asset_id == MapImageAsset.id)
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "LIGHT_POLLUTION",
                )
            )
            if not include_empty:
                stmt = stmt.where(MapImageAsset.has_data.is_(True))
            stmt = _apply_bbox_filter(stmt, south, north, west, east)

            if max_bortle is not None:
                stmt = stmt.where(LpTileMetric.min_bortle <= max_bortle)
            if dark_category:
                stmt = stmt.where(LpTileMetric.dark_category == dark_category.upper())

            rows = session.execute(stmt.order_by(MapImageAsset.south, MapImageAsset.west)).scalars().all()

        tiles = []
        for asset in rows:
            m = asset.lp_metrics
            tiles.append(
                {
                    "id": asset.id,
                    "assetKey": asset.asset_key,
                    "hasData": asset.has_data,
                    "objectKey": asset.object_key,
                    "url": _compose_url(asset.object_key),
                    "bounds": {
                        "south": asset.south,
                        "north": asset.north,
                        "west": asset.west,
                        "east": asset.east,
                    },
                    "width": asset.width,
                    "height": asset.height,
                    "sizeBytes": asset.size_bytes,
                    "metrics": (
                        {
                            "tileKey": m.tile_key,
                            "gridLat": m.grid_lat,
                            "gridLon": m.grid_lon,
                            "minBortle": m.min_bortle,
                            "maxBortle": m.max_bortle,
                            "avgBortle": m.avg_bortle,
                            "darkSkyRatio": m.dark_sky_ratio,
                            "darkCategory": m.dark_category,
                            "bortleHistogram": m.bortle_histogram,
                        }
                        if m
                        else None
                    ),
                }
            )

        payload = {
            "dataset": {
                "id": dataset.id,
                "layerType": dataset.layer_type,
                "namespace": dataset.namespace,
                "referenceYear": dataset.reference_year,
                "sourceName": dataset.source_name,
                "ppd": dataset.ppd,
                "tileSizeDeg": dataset.tile_size_deg,
                "isActive": dataset.is_active,
            },
            "count": len(tiles),
            "tiles": tiles,
        }
        asset_cache.set(cache_key, payload, TTL_STATIC_LAYER_SEC)
        response.headers["X-Cache"] = "MISS"
        return payload

    @router.get("/viirs/latest")
    def get_viirs_latest(
        response: Response,
        south: float | None = Query(None, ge=-90, le=90),
        north: float | None = Query(None, ge=-90, le=90),
        west: float | None = Query(None, ge=-180, le=180),
        east: float | None = Query(None, ge=-180, le=180),
        period: str | None = Query(None, description="Optional period e.g. '2025-11'"),
        namespace: str = Query("production"),
        include_empty: bool = Query(False),
    ) -> dict[str, Any]:
        cache_key = (
            f"viirs:latest:{namespace}:{period}:{south}:{north}:{west}:{east}:{include_empty}"
        )
        response.headers["Cache-Control"] = "public, max-age=300"
        cached = asset_cache.get(cache_key)
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return cached

        with session_scope() as session:
            ds_stmt = select(ImageDataset).where(
                ImageDataset.layer_type == "NASA_VIIRS",
                ImageDataset.namespace == namespace,
            )
            if period:
                ds_stmt = ds_stmt.where(ImageDataset.source_url == period)
            else:
                ds_stmt = ds_stmt.where(ImageDataset.is_active.is_(True))

            dataset = session.execute(ds_stmt.order_by(ImageDataset.id.desc())).scalars().first()
            if dataset is None:
                raise HTTPException(status_code=404, detail="Active NASA VIIRS dataset not found.")

            stmt = (
                select(MapImageAsset)
                .options(joinedload(MapImageAsset.viirs_metrics))
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "NASA_VIIRS",
                )
            )
            if not include_empty:
                stmt = stmt.where(MapImageAsset.has_data.is_(True))
            stmt = _apply_bbox_filter(stmt, south, north, west, east)

            rows = session.execute(stmt.order_by(MapImageAsset.south, MapImageAsset.west)).scalars().all()

        items = []
        for asset in rows:
            m = asset.viirs_metrics
            items.append(
                {
                    "id": asset.id,
                    "assetKey": asset.asset_key,
                    "hasData": asset.has_data,
                    "objectKey": asset.object_key,
                    "url": _compose_url(asset.object_key),
                    "bounds": {
                        "south": asset.south,
                        "north": asset.north,
                        "west": asset.west,
                        "east": asset.east,
                    },
                    "width": asset.width,
                    "height": asset.height,
                    "sizeBytes": asset.size_bytes,
                    "observedAt": _fmt_iso(asset.observed_at),
                    "metrics": (
                        {
                            "productCode": m.product_code,
                            "granuleId": m.granule_id,
                            "compositeType": m.composite_type,
                            "meanRadiance": m.mean_radiance,
                            "p95Radiance": m.p95_radiance,
                            "glowPixelRatio": m.glow_pixel_ratio,
                        }
                        if m
                        else None
                    ),
                }
            )

        payload = {
            "dataset": {
                "id": dataset.id,
                "layerType": dataset.layer_type,
                "namespace": dataset.namespace,
                "referenceYear": dataset.reference_year,
                "period": dataset.source_url,
                "sourceName": dataset.source_name,
                "tileSizeDeg": dataset.tile_size_deg,
                "isActive": dataset.is_active,
            },
            "count": len(items),
            "tiles": items,
        }
        asset_cache.set(cache_key, payload, TTL_STATIC_LAYER_SEC)
        response.headers["X-Cache"] = "MISS"
        return payload

    @router.get("/satellite/latest")
    def get_satellite_latest(
        response: Response,
        area: str = Query("ea"),
        south: float | None = Query(None, ge=-90, le=90),
        north: float | None = Query(None, ge=-90, le=90),
        west: float | None = Query(None, ge=-180, le=180),
        east: float | None = Query(None, ge=-180, le=180),
        namespace: str = Query("production"),
    ) -> dict[str, Any]:
        area_code = area.lower()
        cache_key = f"satellite:latest:{namespace}:{area_code}:{south}:{north}:{west}:{east}"
        response.headers["Cache-Control"] = f"public, max-age={TTL_SATELLITE_LIVE_SEC}"
        cached = asset_cache.get(cache_key)
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return cached

        with session_scope() as session:
            dataset = (
                session.execute(
                    select(ImageDataset)
                    .where(
                        ImageDataset.layer_type == "SATELLITE_CLOUD",
                        ImageDataset.namespace == namespace,
                        ImageDataset.is_active.is_(True),
                    )
                    .order_by(ImageDataset.id.desc())
                )
                .scalars()
                .first()
            )
            if dataset is None:
                raise HTTPException(status_code=404, detail="Active satellite dataset not found.")

            latest_obs = session.execute(
                select(func.max(MapImageAsset.observed_at))
                .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "SATELLITE_CLOUD",
                    SatelliteCloudMetric.area_code == area_code,
                )
            ).scalar_one_or_none()

            if latest_obs is None:
                raise HTTPException(status_code=404, detail=f"No satellite frames found for area={area_code}.")

            stmt = (
                select(MapImageAsset)
                .options(joinedload(MapImageAsset.satellite_metrics))
                .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "SATELLITE_CLOUD",
                    MapImageAsset.observed_at == latest_obs,
                    MapImageAsset.has_data.is_(True),
                    SatelliteCloudMetric.area_code == area_code,
                )
            )
            stmt = _apply_bbox_filter(stmt, south, north, west, east)
            rows = session.execute(stmt.order_by(MapImageAsset.south, MapImageAsset.west)).scalars().all()

        tiles = []
        cloud_values = []
        frame_cloud_pct = None
        for asset in rows:
            m = asset.satellite_metrics
            if m and m.cloud_coverage_pct is not None:
                cloud_values.append(m.cloud_coverage_pct)
            if m and isinstance(m.regional_cloud_stats, dict) and frame_cloud_pct is None:
                frame_cloud_pct = m.regional_cloud_stats.get("frameCloudPct")
            tiles.append(
                {
                    "id": asset.id,
                    "assetKey": asset.asset_key,
                    "objectKey": asset.object_key,
                    "url": _compose_url(asset.object_key),
                    "bounds": {
                        "south": asset.south,
                        "north": asset.north,
                        "west": asset.west,
                        "east": asset.east,
                    },
                    "width": asset.width,
                    "height": asset.height,
                    "sizeBytes": asset.size_bytes,
                    "metrics": (
                        {
                            "satelliteName": m.satellite_name,
                            "channel": m.channel,
                            "areaCode": m.area_code,
                            "cloudCoveragePct": m.cloud_coverage_pct,
                            "clearSkyRatio": m.clear_sky_ratio,
                        }
                        if m
                        else None
                    ),
                }
            )

        avg_cloud = (
            round(float(frame_cloud_pct), 2)
            if frame_cloud_pct is not None
            else (round(sum(cloud_values) / len(cloud_values), 2) if cloud_values else None)
        )
        payload = {
            "observedAt": _fmt_iso(latest_obs),
            "area": area_code,
            "namespace": namespace,
            "cloudCoveragePct": avg_cloud,
            "clearSkyRatio": round(1.0 - avg_cloud / 100.0, 4) if avg_cloud is not None else None,
            "tileCount": len(tiles),
            "tiles": tiles,
        }
        asset_cache.set(cache_key, payload, TTL_SATELLITE_LIVE_SEC)
        response.headers["X-Cache"] = "MISS"
        return payload

    @router.get("/satellite/frames")
    def get_satellite_frames(
        response: Response,
        from_time: str | None = Query(None, alias="from", description="Start UTC ISO-8601"),
        to_time: str | None = Query(None, alias="to", description="End UTC ISO-8601"),
        area: str = Query("ea"),
        max_cloud_pct: float | None = Query(None, ge=0.0, le=100.0),
        south: float | None = Query(None, ge=-90, le=90),
        north: float | None = Query(None, ge=-90, le=90),
        west: float | None = Query(None, ge=-180, le=180),
        east: float | None = Query(None, ge=-180, le=180),
        namespace: str = Query("production"),
        limit: int = Query(48, ge=1, le=288),
    ) -> dict[str, Any]:
        area_code = area.lower()
        start_dt = _parse_iso(from_time) if from_time else None
        end_dt = _parse_iso(to_time) if to_time else None
        if start_dt and end_dt and end_dt < start_dt:
            raise HTTPException(status_code=400, detail="'to' must be >= 'from'.")

        now_utc = datetime.now(timezone.utc)
        is_historical = end_dt is not None and end_dt < (now_utc - timedelta(minutes=15))
        ttl_sec = TTL_SATELLITE_PAST_SEC if is_historical else TTL_SATELLITE_LIVE_SEC

        cache_key = (
            f"satellite:frames:{namespace}:{area_code}:{from_time}:{to_time}:"
            f"{max_cloud_pct}:{south}:{north}:{west}:{east}:{limit}"
        )
        response.headers["Cache-Control"] = f"public, max-age={ttl_sec}"
        cached = asset_cache.get(cache_key)
        if cached is not None:
            response.headers["X-Cache"] = "HIT"
            return cached

        with session_scope() as session:
            dataset = (
                session.execute(
                    select(ImageDataset)
                    .where(
                        ImageDataset.layer_type == "SATELLITE_CLOUD",
                        ImageDataset.namespace == namespace,
                        ImageDataset.is_active.is_(True),
                    )
                    .order_by(ImageDataset.id.desc())
                )
                .scalars()
                .first()
            )
            if dataset is None:
                raise HTTPException(status_code=404, detail="Active satellite dataset not found.")

            # First pick matching distinct observed_at slots (capped by limit)
            slot_stmt = (
                select(MapImageAsset.observed_at)
                .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "SATELLITE_CLOUD",
                    MapImageAsset.has_data.is_(True),
                    MapImageAsset.observed_at.is_not(None),
                    SatelliteCloudMetric.area_code == area_code,
                )
            )
            if start_dt is not None:
                slot_stmt = slot_stmt.where(MapImageAsset.observed_at >= start_dt)
            if end_dt is not None:
                slot_stmt = slot_stmt.where(MapImageAsset.observed_at <= end_dt)
            if max_cloud_pct is not None:
                slot_stmt = slot_stmt.where(SatelliteCloudMetric.cloud_coverage_pct <= max_cloud_pct)
            slot_stmt = _apply_bbox_filter(slot_stmt, south, north, west, east)

            slots = (
                session.execute(
                    slot_stmt.distinct().order_by(MapImageAsset.observed_at.desc()).limit(limit)
                )
                .scalars()
                .all()
            )
            slots = sorted(slots)

            if not slots:
                payload = {
                    "area": area_code,
                    "namespace": namespace,
                    "from": _fmt_iso(start_dt),
                    "to": _fmt_iso(end_dt),
                    "frameCount": 0,
                    "frames": [],
                }
                asset_cache.set(cache_key, payload, ttl_sec)
                response.headers["X-Cache"] = "MISS"
                return payload

            rows_stmt = (
                select(MapImageAsset)
                .options(joinedload(MapImageAsset.satellite_metrics))
                .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
                .where(
                    MapImageAsset.dataset_id == dataset.id,
                    MapImageAsset.layer_type == "SATELLITE_CLOUD",
                    MapImageAsset.has_data.is_(True),
                    MapImageAsset.observed_at.in_(slots),
                    SatelliteCloudMetric.area_code == area_code,
                )
            )
            if max_cloud_pct is not None:
                rows_stmt = rows_stmt.where(SatelliteCloudMetric.cloud_coverage_pct <= max_cloud_pct)
            rows_stmt = _apply_bbox_filter(rows_stmt, south, north, west, east)
            rows = (
                session.execute(
                    rows_stmt.order_by(
                        MapImageAsset.observed_at.asc(),
                        MapImageAsset.south.asc(),
                        MapImageAsset.west.asc(),
                    )
                )
                .scalars()
                .all()
            )

        grouped: OrderedDict[str, dict[str, Any]] = OrderedDict()
        for asset in rows:
            obs_iso = _fmt_iso(asset.observed_at)
            if not obs_iso:
                continue
            m = asset.satellite_metrics
            frame = grouped.setdefault(
                obs_iso,
                {
                    "observedAt": obs_iso,
                    "area": area_code,
                    "cloudCoveragePct": None,
                    "clearSkyRatio": None,
                    "tiles": [],
                    "_cloudVals": [],
                },
            )
            if m and m.cloud_coverage_pct is not None:
                frame["_cloudVals"].append(m.cloud_coverage_pct)
            if (
                frame["cloudCoveragePct"] is None
                and m
                and isinstance(m.regional_cloud_stats, dict)
                and m.regional_cloud_stats.get("frameCloudPct") is not None
            ):
                frame["cloudCoveragePct"] = round(float(m.regional_cloud_stats["frameCloudPct"]), 2)
                frame["clearSkyRatio"] = round(1.0 - frame["cloudCoveragePct"] / 100.0, 4)

            frame["tiles"].append(
                {
                    "id": asset.id,
                    "assetKey": asset.asset_key,
                    "objectKey": asset.object_key,
                    "url": _compose_url(asset.object_key),
                    "bounds": {
                        "south": asset.south,
                        "north": asset.north,
                        "west": asset.west,
                        "east": asset.east,
                    },
                    "width": asset.width,
                    "height": asset.height,
                    "cloudCoveragePct": m.cloud_coverage_pct if m else None,
                    "clearSkyRatio": m.clear_sky_ratio if m else None,
                }
            )

        frames_out = []
        for frame in grouped.values():
            vals = frame.pop("_cloudVals")
            if frame["cloudCoveragePct"] is None and vals:
                avg_c = round(sum(vals) / len(vals), 2)
                frame["cloudCoveragePct"] = avg_c
                frame["clearSkyRatio"] = round(1.0 - avg_c / 100.0, 4)
            frame["tileCount"] = len(frame["tiles"])
            frames_out.append(frame)

        payload = {
            "area": area_code,
            "namespace": namespace,
            "from": _fmt_iso(start_dt),
            "to": _fmt_iso(end_dt),
            "frameCount": len(frames_out),
            "frames": frames_out,
        }
        asset_cache.set(cache_key, payload, ttl_sec)
        response.headers["X-Cache"] = "MISS"
        return payload

    @router.post("/cache/invalidate")
    def invalidate_cache(prefix: str = Query("all", description="lp | viirs | satellite | all")) -> dict[str, Any]:
        key_prefix = "" if prefix == "all" else f"{prefix}:"
        cleared = asset_cache.invalidate_prefix(key_prefix)
        return {"prefix": prefix, "cleared": cleared, "stats": asset_cache.stats()}

    return router
