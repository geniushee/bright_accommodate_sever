"""
Observation Logs Blog API (Step 4 of docs/image_metadata_rdb_design.md):
- Blog CRUD (`observation_logs`) with optional stay link (`stay_id`) or custom coordinates
- Multi-image upload (`observation_log_media`) stored directly in public object storage
- Observation window (`observed_start_at ~ observed_end_at`) cloud range matching
  (`observation_log_cloud_assets` + `avg_cloud_coverage_pct` / `min_cloud_coverage_pct`)
"""

from __future__ import annotations

import io
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import joinedload

from db import (
    MapImageAsset,
    ObservationLog,
    ObservationLogCloudAsset,
    ObservationLogMedia,
    SatelliteCloudMetric,
    Stay,
    session_scope,
)
from storage import CACHE_CONTROL_IMMUTABLE, StorageBackend

ALLOWED_IMAGE_TYPES: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB


def _fmt_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_iso(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid ISO-8601 timestamp: {value}") from exc
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _sync_cloud_assets_for_log(
    session: Any,
    log: ObservationLog,
    *,
    area: str | None = None,
) -> dict[str, Any]:
    """
    Find all SATELLITE_CLOUD tiles covering (log.lat, log.lon) within
    [log.observed_start_at, log.observed_end_at], replace links in
    observation_log_cloud_assets in chronological order, and update
    avg_cloud_coverage_pct / min_cloud_coverage_pct snapshots.
    """
    stmt = (
        select(MapImageAsset)
        .options(joinedload(MapImageAsset.satellite_metrics))
        .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
        .where(
            MapImageAsset.layer_type == "SATELLITE_CLOUD",
            MapImageAsset.has_data.is_(True),
            MapImageAsset.observed_at >= log.observed_start_at,
            MapImageAsset.observed_at <= log.observed_end_at,
            MapImageAsset.south <= log.lat,
            MapImageAsset.north >= log.lat,
            MapImageAsset.west <= log.lon,
            MapImageAsset.east >= log.lon,
        )
        .order_by(MapImageAsset.observed_at.asc(), MapImageAsset.id.asc())
    )
    if area:
        stmt = stmt.where(SatelliteCloudMetric.area_code == area.lower())

    matched_assets = session.execute(stmt).scalars().all()

    session.execute(
        delete(ObservationLogCloudAsset).where(
            ObservationLogCloudAsset.observation_log_id == log.id
        )
    )

    cloud_pcts: list[float] = []
    for idx, asset in enumerate(matched_assets):
        session.add(
            ObservationLogCloudAsset(
                observation_log_id=log.id,
                satellite_asset_id=asset.id,
                display_order=idx,
            )
        )
        m = asset.satellite_metrics
        if m and m.cloud_coverage_pct is not None:
            cloud_pcts.append(float(m.cloud_coverage_pct))

    if cloud_pcts:
        log.avg_cloud_coverage_pct = round(sum(cloud_pcts) / len(cloud_pcts), 2)
        log.min_cloud_coverage_pct = round(min(cloud_pcts), 2)
    else:
        log.avg_cloud_coverage_pct = None
        log.min_cloud_coverage_pct = None

    session.flush()
    return {
        "linkedCount": len(matched_assets),
        "avgCloudCoveragePct": log.avg_cloud_coverage_pct,
        "minCloudCoveragePct": log.min_cloud_coverage_pct,
    }


def _extract_image_dimensions(raw_bytes: bytes) -> tuple[int | None, int | None]:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw_bytes)) as img:
            return int(img.width), int(img.height)
    except Exception:
        return None, None


class ObservationCreateRequest(BaseModel):
    stayId: int | None = None
    title: str = Field(..., min_length=1, max_length=255)
    content: str = ""
    tags: list[str] = Field(default_factory=list)
    equipmentInfo: str | None = Field(None, max_length=255)
    status: str = Field("PUBLISHED", pattern="^(DRAFT|PUBLISHED)$")
    locationName: str | None = Field(None, max_length=255)
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    regionTag: str | None = Field(None, max_length=64)
    observedStartAt: datetime
    observedEndAt: datetime
    skyClarityScore: int | None = Field(None, ge=1, le=5)
    bortleSnapshot: int | None = Field(None, ge=1, le=9)
    autoLinkClouds: bool = True
    cloudArea: str | None = Field(None, description="Optional satellite area filter e.g. 'ea'")


class ObservationUpdateRequest(BaseModel):
    stayId: int | None = None
    title: str | None = Field(None, min_length=1, max_length=255)
    content: str | None = None
    tags: list[str] | None = None
    equipmentInfo: str | None = Field(None, max_length=255)
    status: str | None = Field(None, pattern="^(DRAFT|PUBLISHED)$")
    locationName: str | None = Field(None, max_length=255)
    lat: float | None = Field(None, ge=-90, le=90)
    lon: float | None = Field(None, ge=-180, le=180)
    regionTag: str | None = Field(None, max_length=64)
    observedStartAt: datetime | None = None
    observedEndAt: datetime | None = None
    skyClarityScore: int | None = Field(None, ge=1, le=5)
    bortleSnapshot: int | None = Field(None, ge=1, le=9)
    autoSyncClouds: bool = True


def create_observations_router(storage_backend: StorageBackend) -> APIRouter:
    router = APIRouter(prefix="/api/observations", tags=["observations"])

    def _compose_url(object_key: str | None) -> str | None:
        if not object_key:
            return None
        return storage_backend.public_url(object_key)

    def _serialize_media(m: ObservationLogMedia) -> dict[str, Any]:
        return {
            "id": m.id,
            "observationLogId": m.observation_log_id,
            "objectKey": m.object_key,
            "url": _compose_url(m.object_key),
            "caption": m.caption,
            "sortOrder": m.sort_order,
            "isCover": m.is_cover,
            "width": m.width,
            "height": m.height,
            "sizeBytes": m.size_bytes,
            "contentType": m.content_type,
            "takenAt": _fmt_iso(m.taken_at),
            "createdAt": _fmt_iso(m.created_at),
        }

    def _serialize_cloud_link(link: ObservationLogCloudAsset) -> dict[str, Any]:
        asset = link.satellite_asset
        sm = asset.satellite_metrics if asset else None
        return {
            "assetId": link.satellite_asset_id,
            "displayOrder": link.display_order,
            "observedAt": _fmt_iso(asset.observed_at) if asset else None,
            "assetKey": asset.asset_key if asset else None,
            "objectKey": asset.object_key if asset else None,
            "url": _compose_url(asset.object_key) if asset else None,
            "bounds": (
                {
                    "south": asset.south,
                    "north": asset.north,
                    "west": asset.west,
                    "east": asset.east,
                }
                if asset
                else None
            ),
            "cloudCoveragePct": sm.cloud_coverage_pct if sm else None,
            "clearSkyRatio": sm.clear_sky_ratio if sm else None,
            "areaCode": sm.area_code if sm else None,
        }

    def _serialize_log_summary(log: ObservationLog) -> dict[str, Any]:
        sorted_media = sorted(log.media, key=lambda m: (0 if m.is_cover else 1, m.sort_order, m.id))
        cover = sorted_media[0] if sorted_media else None
        return {
            "id": log.id,
            "stayId": log.stay_id,
            "title": log.title,
            "tags": log.tags or [],
            "equipmentInfo": log.equipment_info,
            "status": log.status,
            "locationName": log.location_name,
            "lat": log.lat,
            "lon": log.lon,
            "regionTag": log.region_tag,
            "observedStartAt": _fmt_iso(log.observed_start_at),
            "observedEndAt": _fmt_iso(log.observed_end_at),
            "skyClarityScore": log.sky_clarity_score,
            "bortleSnapshot": log.bortle_snapshot,
            "avgCloudCoveragePct": log.avg_cloud_coverage_pct,
            "minCloudCoveragePct": log.min_cloud_coverage_pct,
            "coverMediaUrl": _compose_url(cover.object_key) if cover else None,
            "mediaCount": len(log.media),
            "cloudAssetCount": len(log.cloud_links),
            "createdAt": _fmt_iso(log.created_at),
            "updatedAt": _fmt_iso(log.updated_at),
        }

    def _serialize_log_detail(log: ObservationLog) -> dict[str, Any]:
        sorted_media = sorted(log.media, key=lambda m: (m.sort_order, m.id))
        sorted_clouds = sorted(log.cloud_links, key=lambda c: (c.display_order, c.satellite_asset_id))
        stay_info = None
        if log.stay is not None:
            stay_info = {
                "id": log.stay.id,
                "externalContentId": log.stay.external_content_id,
                "title": log.stay.title,
                "addr1": log.stay.addr1,
                "regionTag": log.stay.region_tag,
                "bortle": log.stay.bortle,
                "skyScore": log.stay.sky_score,
            }
        return {
            **_serialize_log_summary(log),
            "content": log.content,
            "stay": stay_info,
            "media": [_serialize_media(m) for m in sorted_media],
            "cloudAssets": [_serialize_cloud_link(c) for c in sorted_clouds],
        }

    @router.get("")
    def list_observations(
        status: str = Query("PUBLISHED", description="PUBLISHED | DRAFT | ALL"),
        stay_id: int | None = Query(None),
        tag: str | None = Query(None),
        from_time: str | None = Query(None, alias="from"),
        to_time: str | None = Query(None, alias="to"),
        south: float | None = Query(None, ge=-90, le=90),
        north: float | None = Query(None, ge=-90, le=90),
        west: float | None = Query(None, ge=-180, le=180),
        east: float | None = Query(None, ge=-180, le=180),
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        start_dt = _parse_iso(from_time) if from_time else None
        end_dt = _parse_iso(to_time) if to_time else None

        with session_scope() as session:
            stmt = select(ObservationLog).options(
                joinedload(ObservationLog.media),
                joinedload(ObservationLog.cloud_links),
            )
            if status.upper() != "ALL":
                stmt = stmt.where(ObservationLog.status == status.upper())
            if stay_id is not None:
                stmt = stmt.where(ObservationLog.stay_id == stay_id)
            if tag:
                stmt = stmt.where(ObservationLog.tags.contains([tag]))
            if start_dt is not None:
                stmt = stmt.where(ObservationLog.observed_end_at >= start_dt)
            if end_dt is not None:
                stmt = stmt.where(ObservationLog.observed_start_at <= end_dt)
            if south is not None:
                stmt = stmt.where(ObservationLog.lat >= south)
            if north is not None:
                stmt = stmt.where(ObservationLog.lat <= north)
            if west is not None:
                stmt = stmt.where(ObservationLog.lon >= west)
            if east is not None:
                stmt = stmt.where(ObservationLog.lon <= east)

            count_stmt = select(func.count(ObservationLog.id))
            if status.upper() != "ALL":
                count_stmt = count_stmt.where(ObservationLog.status == status.upper())
            if stay_id is not None:
                count_stmt = count_stmt.where(ObservationLog.stay_id == stay_id)
            if tag:
                count_stmt = count_stmt.where(ObservationLog.tags.contains([tag]))
            if start_dt is not None:
                count_stmt = count_stmt.where(ObservationLog.observed_end_at >= start_dt)
            if end_dt is not None:
                count_stmt = count_stmt.where(ObservationLog.observed_start_at <= end_dt)
            if south is not None:
                count_stmt = count_stmt.where(ObservationLog.lat >= south)
            if north is not None:
                count_stmt = count_stmt.where(ObservationLog.lat <= north)
            if west is not None:
                count_stmt = count_stmt.where(ObservationLog.lon >= west)
            if east is not None:
                count_stmt = count_stmt.where(ObservationLog.lon <= east)

            total = session.execute(count_stmt).scalar_one()
            rows = (
                session.execute(
                    stmt.order_by(ObservationLog.observed_start_at.desc(), ObservationLog.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
                .unique()
                .scalars()
                .all()
            )
            items = [_serialize_log_summary(log) for log in rows]

        return {"total": int(total), "count": len(items), "items": items}

    @router.post("", status_code=201)
    def create_observation(payload: ObservationCreateRequest) -> dict[str, Any]:
        start_utc = _to_utc(payload.observedStartAt)
        end_utc = _to_utc(payload.observedEndAt)
        if end_utc < start_utc:
            raise HTTPException(status_code=400, detail="observedEndAt must be >= observedStartAt.")

        with session_scope() as session:
            stay: Stay | None = None
            if payload.stayId is not None:
                stay = session.get(Stay, payload.stayId)
                if stay is None:
                    raise HTTPException(status_code=404, detail=f"Stay {payload.stayId} not found.")

            location_name = payload.locationName or (stay.title if stay else None)
            lat = payload.lat if payload.lat is not None else (float(stay.lat) if stay else None)
            lon = payload.lon if payload.lon is not None else (float(stay.lon) if stay else None)
            region_tag = payload.regionTag or (stay.region_tag if stay else None)
            bortle_snapshot = (
                payload.bortleSnapshot
                if payload.bortleSnapshot is not None
                else (stay.bortle if stay else None)
            )

            if not location_name or lat is None or lon is None:
                raise HTTPException(
                    status_code=400,
                    detail="Either stayId or (locationName, lat, lon) must be provided.",
                )

            log = ObservationLog(
                stay_id=stay.id if stay else None,
                title=payload.title,
                content=payload.content,
                tags=payload.tags,
                equipment_info=payload.equipmentInfo,
                status=payload.status,
                location_name=location_name,
                lat=lat,
                lon=lon,
                region_tag=region_tag,
                observed_start_at=start_utc,
                observed_end_at=end_utc,
                sky_clarity_score=payload.skyClarityScore,
                bortle_snapshot=bortle_snapshot,
            )
            session.add(log)
            session.flush()

            if payload.autoLinkClouds:
                _sync_cloud_assets_for_log(session, log, area=payload.cloudArea)

            loaded = (
                session.execute(
                    select(ObservationLog)
                    .options(
                        joinedload(ObservationLog.stay),
                        joinedload(ObservationLog.media),
                        joinedload(ObservationLog.cloud_links)
                        .joinedload(ObservationLogCloudAsset.satellite_asset)
                        .joinedload(MapImageAsset.satellite_metrics),
                    )
                    .where(ObservationLog.id == log.id)
                )
                .unique()
                .scalars()
                .one()
            )
            return _serialize_log_detail(loaded)

    @router.get("/{log_id}")
    def get_observation_detail(log_id: int) -> dict[str, Any]:
        with session_scope() as session:
            log = (
                session.execute(
                    select(ObservationLog)
                    .options(
                        joinedload(ObservationLog.stay),
                        joinedload(ObservationLog.media),
                        joinedload(ObservationLog.cloud_links)
                        .joinedload(ObservationLogCloudAsset.satellite_asset)
                        .joinedload(MapImageAsset.satellite_metrics),
                    )
                    .where(ObservationLog.id == log_id)
                )
                .unique()
                .scalars()
                .first()
            )
            if log is None:
                raise HTTPException(status_code=404, detail=f"Observation log {log_id} not found.")
            return _serialize_log_detail(log)

    @router.patch("/{log_id}")
    def update_observation(log_id: int, payload: ObservationUpdateRequest) -> dict[str, Any]:
        with session_scope() as session:
            log = session.get(ObservationLog, log_id)
            if log is None:
                raise HTTPException(status_code=404, detail=f"Observation log {log_id} not found.")

            window_or_pos_changed = False
            if payload.stayId is not None:
                stay = session.get(Stay, payload.stayId)
                if stay is None:
                    raise HTTPException(status_code=404, detail=f"Stay {payload.stayId} not found.")
                log.stay_id = stay.id
            if payload.title is not None:
                log.title = payload.title
            if payload.content is not None:
                log.content = payload.content
            if payload.tags is not None:
                log.tags = payload.tags
            if payload.equipmentInfo is not None:
                log.equipment_info = payload.equipmentInfo
            if payload.status is not None:
                log.status = payload.status
            if payload.locationName is not None:
                log.location_name = payload.locationName
            if payload.lat is not None:
                log.lat = payload.lat
                window_or_pos_changed = True
            if payload.lon is not None:
                log.lon = payload.lon
                window_or_pos_changed = True
            if payload.regionTag is not None:
                log.region_tag = payload.regionTag
            if payload.observedStartAt is not None:
                log.observed_start_at = _to_utc(payload.observedStartAt)
                window_or_pos_changed = True
            if payload.observedEndAt is not None:
                log.observed_end_at = _to_utc(payload.observedEndAt)
                window_or_pos_changed = True
            if payload.skyClarityScore is not None:
                log.sky_clarity_score = payload.skyClarityScore
            if payload.bortleSnapshot is not None:
                log.bortle_snapshot = payload.bortleSnapshot

            if log.observed_end_at < log.observed_start_at:
                raise HTTPException(status_code=400, detail="observedEndAt must be >= observedStartAt.")

            log.updated_at = datetime.now(timezone.utc)
            session.flush()

            if window_or_pos_changed and payload.autoSyncClouds:
                _sync_cloud_assets_for_log(session, log)

            loaded = (
                session.execute(
                    select(ObservationLog)
                    .options(
                        joinedload(ObservationLog.stay),
                        joinedload(ObservationLog.media),
                        joinedload(ObservationLog.cloud_links)
                        .joinedload(ObservationLogCloudAsset.satellite_asset)
                        .joinedload(MapImageAsset.satellite_metrics),
                    )
                    .where(ObservationLog.id == log.id)
                )
                .unique()
                .scalars()
                .one()
            )
            return _serialize_log_detail(loaded)

    @router.delete("/{log_id}")
    def delete_observation(log_id: int) -> dict[str, Any]:
        with session_scope() as session:
            log = session.get(ObservationLog, log_id)
            if log is None:
                raise HTTPException(status_code=404, detail=f"Observation log {log_id} not found.")
            session.delete(log)
            return {"deleted": True, "observationLogId": log_id}

    @router.post("/{log_id}/media", status_code=201)
    async def upload_observation_media(
        log_id: int,
        file: UploadFile = File(...),
        caption: str | None = Form(None),
        sort_order: int = Form(0),
        is_cover: bool = Form(False),
        taken_at: str | None = Form(None),
    ) -> dict[str, Any]:
        content_type = (file.content_type or "").lower()
        ext = ALLOWED_IMAGE_TYPES.get(content_type)
        if not ext:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported image type: {content_type}. Allowed: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}",
            )

        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Uploaded image exceeds 15 MB limit.")

        width, height = _extract_image_dimensions(raw_bytes)
        taken_dt = _parse_iso(taken_at) if taken_at else None

        with session_scope() as session:
            log = session.get(ObservationLog, log_id)
            if log is None:
                raise HTTPException(status_code=404, detail=f"Observation log {log_id} not found.")

            object_key = f"observations/{log_id}/{uuid.uuid4().hex}.{ext}"
            storage_backend.put_bytes(
                scope="public",
                key=object_key,
                data=raw_bytes,
                content_type=content_type,
                cache_control=CACHE_CONTROL_IMMUTABLE,
            )

            if is_cover:
                session.execute(
                    update(ObservationLogMedia)
                    .where(ObservationLogMedia.observation_log_id == log_id)
                    .values(is_cover=False)
                )

            media = ObservationLogMedia(
                observation_log_id=log_id,
                object_key=object_key,
                caption=caption,
                sort_order=sort_order,
                is_cover=is_cover,
                width=width,
                height=height,
                size_bytes=len(raw_bytes),
                content_type=content_type,
                taken_at=taken_dt,
            )
            session.add(media)
            session.flush()
            return _serialize_media(media)

    @router.delete("/{log_id}/media/{media_id}")
    def delete_observation_media(log_id: int, media_id: int) -> dict[str, Any]:
        with session_scope() as session:
            media = session.execute(
                select(ObservationLogMedia).where(
                    ObservationLogMedia.id == media_id,
                    ObservationLogMedia.observation_log_id == log_id,
                )
            ).scalars().first()
            if media is None:
                raise HTTPException(status_code=404, detail=f"Media {media_id} not found.")
            session.delete(media)
            return {"deleted": True, "mediaId": media_id}

    @router.post("/{log_id}/clouds/sync")
    def sync_observation_clouds(
        log_id: int,
        area: str | None = Query(None, description="Optional satellite area filter e.g. 'ea'"),
    ) -> dict[str, Any]:
        with session_scope() as session:
            log = session.get(ObservationLog, log_id)
            if log is None:
                raise HTTPException(status_code=404, detail=f"Observation log {log_id} not found.")
            result = _sync_cloud_assets_for_log(session, log, area=area)
            return {"observationLogId": log_id, **result}

    return router
