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
    Stay,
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


def compute_sky_score(lp_value: int | None, bortle: int | None) -> float | None:
    """Compute a 0..100 stargazing sky quality score from lp_value (0..15) or bortle (1..9)."""
    if lp_value is not None:
        clamped = max(0, min(15, int(lp_value)))
        return round((15 - clamped) / 15.0 * 100.0, 1)
    if bortle is not None:
        clamped = max(1, min(9, int(bortle)))
        return round((9 - clamped) / 8.0 * 100.0, 1)
    return None


def sync_stays_list(
    session: Session,
    stays: list[dict[str, Any]],
    *,
    lp_eval_year: int = 2025,
) -> dict[str, Any]:
    """UPSERT refined stays (with light pollution evaluation year/score) into stays table."""
    now_utc = datetime.now(timezone.utc)
    upserted = 0

    for item in stays:
        ext_id = str(item.get("external_content_id") or item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not ext_id or not title:
            continue
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue

        raw_lp = item.get("lp_value") if "lp_value" in item else item.get("lpValue")
        lp_val = max(0, min(15, int(raw_lp))) if raw_lp is not None else None
        raw_bortle = item.get("bortle")
        bortle_val = max(1, min(9, int(raw_bortle))) if raw_bortle is not None else None
        raw_score = item.get("sky_score") if "sky_score" in item else item.get("skyScore")
        sky_score = (
            max(0.0, min(100.0, float(raw_score)))
            if raw_score is not None
            else compute_sky_score(lp_val, bortle_val)
        )
        eval_year = int(item.get("lp_eval_year") or item.get("lpEvalYear") or lp_eval_year)
        addr1 = item.get("addr1") or None
        addr2 = item.get("addr2") or None
        tel = item.get("tel") or None
        first_image = (
            item.get("first_image")
            or item.get("firstImage")
            or item.get("firstimage")
            or None
        )
        area_code = str(item.get("area_code") or item.get("areaCode") or item.get("areacode") or "").strip() or None
        sigungu_code = (
            str(item.get("sigungu_code") or item.get("sigunguCode") or item.get("sigungucode") or "").strip() or None
        )
        bortle_name = item.get("bortle_name") or item.get("bortleName") or None
        naver_place_id = item.get("naver_place_id") or item.get("naverPlaceId") or None
        region_tag = item.get("region_tag") or item.get("regionTag") or None

        stmt = (
            pg_insert(Stay)
            .values(
                external_content_id=ext_id,
                title=title,
                addr1=addr1,
                addr2=addr2,
                tel=tel,
                first_image=first_image,
                area_code=area_code,
                sigungu_code=sigungu_code,
                lat=lat,
                lon=lon,
                region_tag=region_tag,
                lp_eval_year=eval_year,
                lp_value=lp_val,
                bortle=bortle_val,
                bortle_name=bortle_name,
                sky_score=sky_score,
                naver_place_id=naver_place_id,
                evaluated_at=now_utc,
                updated_at=now_utc,
            )
            .on_conflict_do_update(
                index_elements=["external_content_id"],
                set_={
                    "title": title,
                    "addr1": addr1,
                    "addr2": addr2,
                    "tel": tel,
                    "first_image": first_image,
                    "area_code": area_code,
                    "sigungu_code": sigungu_code,
                    "lat": lat,
                    "lon": lon,
                    "region_tag": region_tag,
                    "lp_eval_year": eval_year,
                    "lp_value": lp_val,
                    "bortle": bortle_val,
                    "bortle_name": bortle_name,
                    "sky_score": sky_score,
                    "naver_place_id": naver_place_id if naver_place_id is not None else Stay.naver_place_id,
                    "evaluated_at": now_utc,
                    "updated_at": now_utc,
                },
            )
        )
        session.execute(stmt)
        upserted += 1

    return {"upsertedStays": upserted, "lpEvalYear": lp_eval_year}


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
