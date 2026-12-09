"""
RDB-backed Stays & Stay Reviews API.
Stays are decoupled from map image assets and indexed by (bortle ASC, lp_value ASC, lat, lon)
and (lat, lon, bortle ASC, lp_value ASC) for fast map viewport search and Bortle-ordered listing.
Each stay includes Naver Map web landing URL (naverMapUrl) and mobile app deep link (naverMapAppUrl).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from db import (
    MapImageAsset,
    SatelliteCloudMetric,
    Stay,
    StayReview,
    compute_sky_score,
    is_app_db_configured,
    session_scope,
)
from stays.naver_map import build_naver_map_urls
from stays.spatial import calculate_distance_km, get_top_nearest_stays, load_stays_from_backend
from storage import StorageBackend


def _fmt_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    utc_dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class StayReviewSummaryResponse(BaseModel):
    count: int = Field(0, description="리뷰 개수")
    avgRating: float | None = Field(None, description="평균 평점 (1..5)")
    avgSkyClarity: float | None = Field(None, description="평균 별 관측 체감 점수 (1..5)")


class StayItemResponse(BaseModel):
    id: int | str = Field(..., description="내부 DB ID (JSON 폴백 시 TourAPI contentId)")
    externalContentId: str | None = Field(None, description="한국관광공사 TourAPI contentId")
    title: str = Field(..., description="숙소명")
    addr1: str | None = Field(None, description="기본 주소")
    addr2: str | None = Field(None, description="상세 주소")
    tel: str | None = Field(None, description="전화번호")
    firstImage: str | None = Field(None, description="대표 이미지 URL")
    areaCode: str | None = Field(None, description="TourAPI 시도 코드")
    sigunguCode: str | None = Field(None, description="TourAPI 시군구 코드")
    lat: float = Field(..., description="위도")
    lon: float = Field(..., description="경도")
    regionTag: str | None = Field(None, description="권역 태그")
    lpEvalYear: int | None = Field(None, description="광공해 평가 기준 연도")
    lpValue: int | None = Field(None, description="광공해 원본 레벨 (0..15, 낮을수록 어두움)")
    bortle: int | None = Field(None, description="Bortle 등급 (1..9, 낮을수록 어두움)")
    bortleName: str | None = Field(None, description="Bortle 등급 설명")
    skyScore: float | None = Field(None, description="별관측 종합 점수 (0..100)")
    naverPlaceId: str | None = Field(None, description="네이버 플레이스 ID (보유 시)")
    naverMapUrl: str = Field(..., description="네이버 지도 웹 랜딩 URL")
    naverMapAppUrl: str = Field(..., description="네이버 지도 모바일 앱 딥링크 (nmap://place)")
    evaluatedAt: str | None = Field(None, description="광공해 평가 시각 (UTC ISO-8601)")
    updatedAt: str | None = Field(None, description="최종 갱신 시각 (UTC ISO-8601)")
    distanceKm: float | None = Field(None, description="기준 좌표로부터의 거리 (km, /nearby 전용)")
    reviewSummary: StayReviewSummaryResponse | None = Field(None, description="리뷰 요약")


class StayListResponse(BaseModel):
    total: int = Field(..., description="필터 조건에 해당하는 전체 숙소 수")
    count: int = Field(..., description="현재 페이지 반환 숙소 수")
    items: list[StayItemResponse] = Field(default_factory=list, description="Bortle 오름차순 정렬된 숙소 목록")


def _serialize_stay(
    stay: Stay,
    *,
    distance_km: float | None = None,
    review_count: int = 0,
    avg_rating: float | None = None,
    avg_sky_clarity: float | None = None,
) -> dict[str, Any]:
    naver_urls = build_naver_map_urls(
        title=stay.title,
        lat=float(stay.lat),
        lon=float(stay.lon),
        addr1=stay.addr1,
        naver_place_id=stay.naver_place_id,
    )
    data: dict[str, Any] = {
        "id": stay.id,
        "externalContentId": stay.external_content_id,
        "title": stay.title,
        "addr1": stay.addr1,
        "addr2": stay.addr2,
        "tel": stay.tel,
        "firstImage": stay.first_image,
        "areaCode": stay.area_code,
        "sigunguCode": stay.sigungu_code,
        "lat": stay.lat,
        "lon": stay.lon,
        "regionTag": stay.region_tag,
        "lpEvalYear": stay.lp_eval_year,
        "lpValue": stay.lp_value,
        "bortle": stay.bortle,
        "bortleName": stay.bortle_name,
        "skyScore": stay.sky_score,
        "naverPlaceId": stay.naver_place_id,
        "naverMapUrl": naver_urls["naverMapUrl"],
        "naverMapAppUrl": naver_urls["naverMapAppUrl"],
        "evaluatedAt": _fmt_iso(stay.evaluated_at),
        "updatedAt": _fmt_iso(stay.updated_at),
        "reviewSummary": {
            "count": review_count,
            "avgRating": round(float(avg_rating), 2) if avg_rating is not None else None,
            "avgSkyClarity": round(float(avg_sky_clarity), 2) if avg_sky_clarity is not None else None,
        },
    }
    if distance_km is not None:
        data["distanceKm"] = distance_km
    return data


def _serialize_json_stay(raw: dict[str, Any]) -> dict[str, Any]:
    lat = float(raw["lat"])
    lon = float(raw["lon"])
    title = str(raw.get("title", "")).strip()
    addr1 = raw.get("addr1") or None
    naver_place_id = raw.get("naverPlaceId") or raw.get("naver_place_id") or None
    naver_urls = build_naver_map_urls(
        title=title,
        lat=lat,
        lon=lon,
        addr1=addr1,
        naver_place_id=naver_place_id,
    )
    lp_value = raw.get("lpValue") if "lpValue" in raw else raw.get("lp_value")
    bortle = raw.get("bortle")
    sky_score = raw.get("skyScore") if "skyScore" in raw else compute_sky_score(lp_value, bortle)
    ext_id = str(raw.get("externalContentId") or raw.get("id") or "")
    data: dict[str, Any] = {
        "id": raw.get("id", ext_id),
        "externalContentId": ext_id or None,
        "title": title,
        "addr1": addr1,
        "addr2": raw.get("addr2") or None,
        "tel": raw.get("tel") or None,
        "firstImage": raw.get("firstImage") or raw.get("firstimage") or None,
        "areaCode": str(raw.get("areaCode") or raw.get("areacode") or "") or None,
        "sigunguCode": str(raw.get("sigunguCode") or raw.get("sigungucode") or "") or None,
        "lat": lat,
        "lon": lon,
        "regionTag": raw.get("regionTag") or None,
        "lpEvalYear": raw.get("lpEvalYear"),
        "lpValue": lp_value,
        "bortle": bortle,
        "bortleName": raw.get("bortleName") or None,
        "skyScore": sky_score,
        "naverPlaceId": naver_place_id,
        "naverMapUrl": raw.get("naverMapUrl") or naver_urls["naverMapUrl"],
        "naverMapAppUrl": raw.get("naverMapAppUrl") or naver_urls["naverMapAppUrl"],
        "evaluatedAt": raw.get("evaluatedAt"),
        "updatedAt": raw.get("updatedAt"),
        "reviewSummary": {"count": 0, "avgRating": None, "avgSkyClarity": None},
    }
    if "distanceKm" in raw and raw["distanceKm"] is not None:
        data["distanceKm"] = raw["distanceKm"]
    return data


def _serialize_review(review: StayReview) -> dict[str, Any]:
    return {
        "id": review.id,
        "stayId": review.stay_id,
        "rating": review.rating,
        "skyClarityScore": review.sky_clarity_score,
        "visitedAt": _fmt_iso(review.visited_at),
        "cloudCoveragePctSnapshot": review.cloud_coverage_pct_snapshot,
        "content": review.content,
        "createdAt": _fmt_iso(review.created_at),
    }


def _resolve_stay(session: Any, stay_id_or_ext: str) -> Stay | None:
    if stay_id_or_ext.isdigit():
        stay = session.execute(
            select(Stay).where(
                or_(Stay.id == int(stay_id_or_ext), Stay.external_content_id == stay_id_or_ext)
            )
        ).scalars().first()
        return stay
    return session.execute(
        select(Stay).where(Stay.external_content_id == stay_id_or_ext)
    ).scalars().first()


def _lookup_cloud_snapshot(
    session: Any,
    *,
    lat: float,
    lon: float,
    visited_at: datetime,
    window_minutes: int = 30,
) -> float | None:
    start_dt = visited_at - timedelta(minutes=window_minutes)
    end_dt = visited_at + timedelta(minutes=window_minutes)
    rows = session.execute(
        select(MapImageAsset.observed_at, SatelliteCloudMetric.cloud_coverage_pct)
        .join(SatelliteCloudMetric, SatelliteCloudMetric.asset_id == MapImageAsset.id)
        .where(
            MapImageAsset.layer_type == "SATELLITE_CLOUD",
            MapImageAsset.has_data.is_(True),
            MapImageAsset.observed_at >= start_dt,
            MapImageAsset.observed_at <= end_dt,
            MapImageAsset.south <= lat,
            MapImageAsset.north >= lat,
            MapImageAsset.west <= lon,
            MapImageAsset.east >= lon,
            SatelliteCloudMetric.cloud_coverage_pct.is_not(None),
        )
    ).all()
    if not rows:
        return None
    nearest = min(rows, key=lambda r: abs((_to_utc(r[0]) - visited_at).total_seconds()))
    return round(float(nearest[1]), 2)


class StayUpsertRequest(BaseModel):
    externalContentId: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=255)
    addr1: str | None = None
    addr2: str | None = None
    tel: str | None = Field(None, max_length=64)
    firstImage: str | None = None
    areaCode: str | None = Field(None, max_length=16)
    sigunguCode: str | None = Field(None, max_length=16)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    regionTag: str | None = Field(None, max_length=64)
    lpEvalYear: int | None = Field(2025, ge=2000, le=2100)
    lpValue: int | None = Field(None, ge=0, le=15)
    bortle: int | None = Field(None, ge=1, le=9)
    bortleName: str | None = Field(None, max_length=64)
    skyScore: float | None = Field(None, ge=0.0, le=100.0)
    naverPlaceId: str | None = Field(None, max_length=64)


class StayReviewCreateRequest(BaseModel):
    rating: int = Field(..., ge=1, le=5)
    skyClarityScore: int | None = Field(None, ge=1, le=5)
    visitedAt: datetime | None = None
    cloudCoveragePctSnapshot: float | None = Field(None, ge=0.0, le=100.0)
    content: str | None = None


def _list_stays_from_json(
    storage_backend: StorageBackend,
    *,
    south: float | None,
    north: float | None,
    west: float | None,
    east: float | None,
    max_bortle: int | None,
    min_sky_score: float | None,
    region_tag: str | None,
    area_code: str | None,
    q: str | None,
    sort: str,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    raw_list = load_stays_from_backend(storage_backend)
    items = [_serialize_json_stay(s) for s in raw_list if "lat" in s and "lon" in s]

    if south is not None:
        items = [s for s in items if s["lat"] >= south]
    if north is not None:
        items = [s for s in items if s["lat"] <= north]
    if west is not None:
        items = [s for s in items if s["lon"] >= west]
    if east is not None:
        items = [s for s in items if s["lon"] <= east]
    if max_bortle is not None:
        items = [s for s in items if s["bortle"] is not None and int(s["bortle"]) <= max_bortle]
    if min_sky_score is not None:
        items = [s for s in items if s["skyScore"] is not None and float(s["skyScore"]) >= min_sky_score]
    if region_tag:
        items = [s for s in items if s["regionTag"] == region_tag]
    if area_code:
        items = [s for s in items if s["areaCode"] == area_code]
    if q:
        kw = q.strip().lower()
        items = [
            s
            for s in items
            if kw in (s["title"] or "").lower() or kw in (s["addr1"] or "").lower()
        ]

    if sort == "sky_score_desc":
        items.sort(
            key=lambda s: (
                -(s["skyScore"] if s["skyScore"] is not None else -1.0),
                s["bortle"] if s["bortle"] is not None else 99,
                s["lpValue"] if s["lpValue"] is not None else 99,
                str(s["id"]),
            )
        )
    else:
        items.sort(
            key=lambda s: (
                s["bortle"] if s["bortle"] is not None else 99,
                s["lpValue"] if s["lpValue"] is not None else 99,
                str(s["title"]),
                str(s["id"]),
            )
        )

    total = len(items)
    sliced = items[offset : offset + limit]
    return {"total": total, "count": len(sliced), "items": sliced}


def create_stays_router(storage_backend: StorageBackend) -> APIRouter:
    router = APIRouter(prefix="/api/stays", tags=["stays"])

    @router.get("", response_model=StayListResponse, summary="숙소 목록 조회 (Viewport + Bortle 오름차순)")
    def list_stays(
        south: float | None = Query(None, ge=-90, le=90, description="지도 Viewport 남단 위도"),
        north: float | None = Query(None, ge=-90, le=90, description="지도 Viewport 북단 위도"),
        west: float | None = Query(None, ge=-180, le=180, description="지도 Viewport 서단 경도"),
        east: float | None = Query(None, ge=-180, le=180, description="지도 Viewport 동단 경도"),
        max_bortle: int | None = Query(None, ge=1, le=9, description="최대 Bortle 등급 상한 (1..9)"),
        eval_year: int | None = Query(None, description="광공해 평가 기준 연도"),
        min_sky_score: float | None = Query(None, ge=0.0, le=100.0, description="최소 별관측 점수 (0..100)"),
        region_tag: str | None = Query(None, description="권역 태그"),
        area_code: str | None = Query(None, description="TourAPI 시도 코드 (예: 32)"),
        q: str | None = Query(None, description="숙소명 또는 주소 검색어"),
        sort: Literal["bortle_asc", "sky_score_desc"] = Query(
            "bortle_asc",
            description="정렬 기준 (기본값: bortle_asc - Bortle 오름차순, lpValue 오름차순)",
        ),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        if not is_app_db_configured():
            return _list_stays_from_json(
                storage_backend,
                south=south,
                north=north,
                west=west,
                east=east,
                max_bortle=max_bortle,
                min_sky_score=min_sky_score,
                region_tag=region_tag,
                area_code=area_code,
                q=q,
                sort=sort,
                limit=limit,
                offset=offset,
            )

        with session_scope() as session:
            has_any_stay = session.execute(select(Stay.id).limit(1)).first() is not None
            if not has_any_stay:
                return _list_stays_from_json(
                    storage_backend,
                    south=south,
                    north=north,
                    west=west,
                    east=east,
                    max_bortle=max_bortle,
                    min_sky_score=min_sky_score,
                    region_tag=region_tag,
                    area_code=area_code,
                    q=q,
                    sort=sort,
                    limit=limit,
                    offset=offset,
                )

            stmt = select(Stay)
            if south is not None:
                stmt = stmt.where(Stay.lat >= south)
            if north is not None:
                stmt = stmt.where(Stay.lat <= north)
            if west is not None:
                stmt = stmt.where(Stay.lon >= west)
            if east is not None:
                stmt = stmt.where(Stay.lon <= east)
            if max_bortle is not None:
                stmt = stmt.where(Stay.bortle <= max_bortle)
            if eval_year is not None:
                stmt = stmt.where(Stay.lp_eval_year == eval_year)
            if min_sky_score is not None:
                stmt = stmt.where(Stay.sky_score >= min_sky_score)
            if region_tag:
                stmt = stmt.where(Stay.region_tag == region_tag)
            if area_code:
                stmt = stmt.where(Stay.area_code == area_code)
            if q:
                pattern = f"%{q.strip()}%"
                stmt = stmt.where(or_(Stay.title.ilike(pattern), Stay.addr1.ilike(pattern)))

            total = session.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()

            if sort == "sky_score_desc":
                order_cols = (
                    Stay.sky_score.desc().nullslast(),
                    Stay.bortle.asc().nullslast(),
                    Stay.lp_value.asc().nullslast(),
                    Stay.id.asc(),
                )
            else:
                order_cols = (
                    Stay.bortle.asc().nullslast(),
                    Stay.lp_value.asc().nullslast(),
                    Stay.id.asc(),
                )

            rows = (
                session.execute(stmt.order_by(*order_cols).offset(offset).limit(limit))
                .scalars()
                .all()
            )

            stay_ids = [s.id for s in rows]
            stats_map: dict[int, tuple[int, float | None, float | None]] = {}
            if stay_ids:
                agg_rows = session.execute(
                    select(
                        StayReview.stay_id,
                        func.count(StayReview.id),
                        func.avg(StayReview.rating),
                        func.avg(StayReview.sky_clarity_score),
                    )
                    .where(StayReview.stay_id.in_(stay_ids))
                    .group_by(StayReview.stay_id)
                ).all()
                for sid, cnt, avg_r, avg_c in agg_rows:
                    stats_map[int(sid)] = (int(cnt), avg_r, avg_c)

        items = [
            _serialize_stay(
                s,
                review_count=stats_map.get(s.id, (0, None, None))[0],
                avg_rating=stats_map.get(s.id, (0, None, None))[1],
                avg_sky_clarity=stats_map.get(s.id, (0, None, None))[2],
            )
            for s in rows
        ]
        return {"total": int(total), "count": len(items), "items": items}

    @router.post("", status_code=201, response_model=StayItemResponse, summary="숙소 등록 / UPSERT")
    def upsert_stay(payload: StayUpsertRequest) -> dict[str, Any]:
        now_utc = datetime.now(timezone.utc)
        sky_score = (
            payload.skyScore
            if payload.skyScore is not None
            else compute_sky_score(payload.lpValue, payload.bortle)
        )
        with session_scope() as session:
            stmt = (
                pg_insert(Stay)
                .values(
                    external_content_id=payload.externalContentId,
                    title=payload.title,
                    addr1=payload.addr1,
                    addr2=payload.addr2,
                    tel=payload.tel,
                    first_image=payload.firstImage,
                    area_code=payload.areaCode,
                    sigungu_code=payload.sigunguCode,
                    lat=payload.lat,
                    lon=payload.lon,
                    region_tag=payload.regionTag,
                    lp_eval_year=payload.lpEvalYear,
                    lp_value=payload.lpValue,
                    bortle=payload.bortle,
                    bortle_name=payload.bortleName,
                    sky_score=sky_score,
                    naver_place_id=payload.naverPlaceId,
                    evaluated_at=now_utc if (payload.lpValue is not None or payload.bortle is not None) else None,
                    updated_at=now_utc,
                )
                .on_conflict_do_update(
                    index_elements=["external_content_id"],
                    set_={
                        "title": payload.title,
                        "addr1": payload.addr1,
                        "addr2": payload.addr2,
                        "tel": payload.tel,
                        "first_image": payload.firstImage,
                        "area_code": payload.areaCode,
                        "sigungu_code": payload.sigunguCode,
                        "lat": payload.lat,
                        "lon": payload.lon,
                        "region_tag": payload.regionTag,
                        "lp_eval_year": payload.lpEvalYear,
                        "lp_value": payload.lpValue,
                        "bortle": payload.bortle,
                        "bortle_name": payload.bortleName,
                        "sky_score": sky_score,
                        "naver_place_id": payload.naverPlaceId
                        if payload.naverPlaceId is not None
                        else Stay.naver_place_id,
                        "evaluated_at": now_utc
                        if (payload.lpValue is not None or payload.bortle is not None)
                        else Stay.evaluated_at,
                        "updated_at": now_utc,
                    },
                )
                .returning(Stay.id)
            )
            stay_id = int(session.execute(stmt).scalar_one())
            stay = session.get(Stay, stay_id)
            return _serialize_stay(stay)

    @router.get("/nearby", response_model=list[StayItemResponse], summary="좌표 기준 인근 청정 숙소 검색")
    def get_nearby_stays(
        lat: float = Query(..., description="Center latitude"),
        lon: float = Query(..., description="Center longitude"),
        limit: int = Query(10, ge=1, le=50),
        max_bortle: int = Query(5, ge=1, le=9),
        eval_year: int | None = Query(None),
        min_sky_score: float | None = Query(None, ge=0.0, le=100.0),
    ) -> list[dict[str, Any]]:
        """Returns top nearest Bortle <= max_bortle stays around (lat, lon) from RDB (with JSON fallback)."""
        if not is_app_db_configured():
            stays_json = load_stays_from_backend(storage_backend)
            nearest = get_top_nearest_stays(stays_json, lat, lon, limit=limit, max_bortle=max_bortle)
            return [_serialize_json_stay(s) for s in nearest]

        with session_scope() as session:
            stmt = select(Stay).where(or_(Stay.bortle.is_(None), Stay.bortle <= max_bortle))
            if eval_year is not None:
                stmt = stmt.where(Stay.lp_eval_year == eval_year)
            if min_sky_score is not None:
                stmt = stmt.where(Stay.sky_score >= min_sky_score)
            rows = session.execute(stmt).scalars().all()

            if not rows:
                stays_json = load_stays_from_backend(storage_backend)
                nearest = get_top_nearest_stays(stays_json, lat, lon, limit=limit, max_bortle=max_bortle)
                return [_serialize_json_stay(s) for s in nearest]

            scored = [
                (calculate_distance_km(lat, lon, float(s.lat), float(s.lon)), s)
                for s in rows
            ]
            scored.sort(key=lambda pair: (pair[0], pair[1].bortle or 99))
            top = scored[:limit]

            stay_ids = [s.id for _, s in top]
            stats_map: dict[int, tuple[int, float | None, float | None]] = {}
            if stay_ids:
                agg_rows = session.execute(
                    select(
                        StayReview.stay_id,
                        func.count(StayReview.id),
                        func.avg(StayReview.rating),
                        func.avg(StayReview.sky_clarity_score),
                    )
                    .where(StayReview.stay_id.in_(stay_ids))
                    .group_by(StayReview.stay_id)
                ).all()
                for sid, cnt, avg_r, avg_c in agg_rows:
                    stats_map[int(sid)] = (int(cnt), avg_r, avg_c)

        return [
            _serialize_stay(
                s,
                distance_km=dist,
                review_count=stats_map.get(s.id, (0, None, None))[0],
                avg_rating=stats_map.get(s.id, (0, None, None))[1],
                avg_sky_clarity=stats_map.get(s.id, (0, None, None))[2],
            )
            for dist, s in top
        ]

    @router.get("/{stay_id}", response_model=StayItemResponse, summary="숙소 단건 상세 조회")
    def get_stay_detail(stay_id: str) -> dict[str, Any]:
        if is_app_db_configured():
            with session_scope() as session:
                stay = _resolve_stay(session, stay_id)
                if stay is not None:
                    agg = session.execute(
                        select(
                            func.count(StayReview.id),
                            func.avg(StayReview.rating),
                            func.avg(StayReview.sky_clarity_score),
                        ).where(StayReview.stay_id == stay.id)
                    ).one()
                    return _serialize_stay(
                        stay,
                        review_count=int(agg[0] or 0),
                        avg_rating=agg[1],
                        avg_sky_clarity=agg[2],
                    )

        # Fallback to JSON storage for backward compatibility
        stays_json = load_stays_from_backend(storage_backend)
        for s in stays_json:
            if str(s.get("id")) == stay_id:
                return _serialize_json_stay(s)
        raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")

    @router.get("/{stay_id}/reviews")
    def list_stay_reviews(
        stay_id: str,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        with session_scope() as session:
            stay = _resolve_stay(session, stay_id)
            if stay is None:
                raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")

            total = session.execute(
                select(func.count(StayReview.id)).where(StayReview.stay_id == stay.id)
            ).scalar_one()
            rows = (
                session.execute(
                    select(StayReview)
                    .where(StayReview.stay_id == stay.id)
                    .order_by(StayReview.created_at.desc(), StayReview.id.desc())
                    .offset(offset)
                    .limit(limit)
                )
                .scalars()
                .all()
            )
            return {
                "stayId": stay.id,
                "total": int(total),
                "count": len(rows),
                "reviews": [_serialize_review(r) for r in rows],
            }

    @router.post("/{stay_id}/reviews", status_code=201)
    def create_stay_review(stay_id: str, payload: StayReviewCreateRequest) -> dict[str, Any]:
        with session_scope() as session:
            stay = _resolve_stay(session, stay_id)
            if stay is None:
                raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")

            visited_utc = _to_utc(payload.visitedAt)
            cloud_snapshot = payload.cloudCoveragePctSnapshot
            if cloud_snapshot is None and visited_utc is not None:
                cloud_snapshot = _lookup_cloud_snapshot(
                    session,
                    lat=float(stay.lat),
                    lon=float(stay.lon),
                    visited_at=visited_utc,
                )

            review = StayReview(
                stay_id=stay.id,
                rating=payload.rating,
                sky_clarity_score=payload.skyClarityScore,
                visited_at=visited_utc,
                cloud_coverage_pct_snapshot=cloud_snapshot,
                content=payload.content,
            )
            session.add(review)
            session.flush()
            return _serialize_review(review)

    @router.delete("/{stay_id}/reviews/{review_id}")
    def delete_stay_review(stay_id: str, review_id: int) -> dict[str, Any]:
        with session_scope() as session:
            stay = _resolve_stay(session, stay_id)
            if stay is None:
                raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")
            review = session.execute(
                select(StayReview).where(StayReview.id == review_id, StayReview.stay_id == stay.id)
            ).scalars().first()
            if review is None:
                raise HTTPException(status_code=404, detail=f"Review {review_id} not found.")
            session.delete(review)
            return {"deleted": True, "reviewId": review_id}

    return router
