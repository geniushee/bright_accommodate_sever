"""
TourAPI (KorService2) nationwide accommodation collector & light pollution Bortle evaluator.
Reads world/asia light pollution PNG from raw storage (MinIO / Cloudflare R2 / local),
evaluates each stay's (lat, lon) pixel to lpValue (0..15) and Bortle scale (1..9),
sorts ascending by (bortle, lpValue), attaches Naver Map landing URLs,
and publishes to PostgreSQL (stays) and public object storage.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from PIL import Image

try:
    from settings import (
        get_http_user_agent,
        get_stays_area_codes,
        get_stays_max_bortle,
        get_stays_object_key,
        get_stays_target_limit,
        get_tour_api_base_url,
    )
    from stays.naver_map import build_naver_map_urls
    from storage import (
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import (
        get_http_user_agent,
        get_stays_area_codes,
        get_stays_max_bortle,
        get_stays_object_key,
        get_stays_target_limit,
        get_tour_api_base_url,
    )
    from stays.naver_map import build_naver_map_urls
    from storage import (
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )

# Nationwide 17 administrative area codes for TourAPI KorService2
ALL_TOUR_AREAS: list[tuple[int, str]] = [
    (1, "서울특별시"),
    (2, "인천광역시"),
    (3, "대전광역시"),
    (4, "대구광역시"),
    (5, "광주광역시"),
    (6, "부산광역시"),
    (7, "울산광역시"),
    (8, "세종특별자치시"),
    (31, "경기도"),
    (32, "강원특별자치도"),
    (33, "충청북도"),
    (34, "충청남도"),
    (35, "경상북도"),
    (36, "경상남도"),
    (37, "전북특별자치도"),
    (38, "전라남도"),
    (39, "제주특별자치도"),
]

# Canonical David Lorenz Light Pollution Atlas RGB -> ordered brightness level (0..15)
LORENZ_RGB_LEVEL: dict[tuple[int, int, int], int] = {
    (0, 0, 0): 0,
    (34, 34, 34): 1,
    (66, 66, 66): 2,
    (20, 47, 114): 3,
    (33, 84, 216): 4,
    (15, 87, 20): 5,
    (31, 161, 42): 6,
    (110, 100, 30): 7,
    (184, 166, 37): 8,
    (191, 100, 30): 9,
    (253, 150, 80): 10,
    (251, 90, 73): 11,
    (251, 153, 138): 12,
    (160, 160, 160): 13,
    (242, 242, 242): 14,
    (255, 255, 255): 15,
}


def rgb_to_lp_level(rgb: tuple[int, int, int]) -> int:
    """Map an RGB pixel from a Lorenz light pollution PNG to ordered level 0..15."""
    if rgb in LORENZ_RGB_LEVEL:
        return LORENZ_RGB_LEVEL[rgb]
    nearest = min(
        LORENZ_RGB_LEVEL.keys(),
        key=lambda c: (c[0] - rgb[0]) ** 2 + (c[1] - rgb[1]) ** 2 + (c[2] - rgb[2]) ** 2,
    )
    return LORENZ_RGB_LEVEL[nearest]


def _value_to_bortle(val: int) -> tuple[int, str]:
    if val <= 1:
        return 1, "Bortle 1 (완전 자연 칠흑)"
    if val == 2:
        return 2, "Bortle 2 (진정한 어두운 밤하늘)"
    if val in (3, 4):
        return 3, "Bortle 3 (시골 밤하늘, 은하수 선명)"
    if val in (5, 6, 7):
        return 4, "Bortle 4 (시골/교외 전환, 은하수 뚜렷)"
    if val in (8, 9):
        return 5, "Bortle 5 (교외 밤하늘, 은하수 윤곽)"
    if val in (10, 11):
        return 6, "Bortle 6 (밝은 교외 밤하늘)"
    if val in (12, 13):
        return 7, "Bortle 7 (도시/교외 전환)"
    if val == 14:
        return 8, "Bortle 8 (도심 밤하늘)"
    return 9, "Bortle 9 (도심 중심부)"


def _classify_region_tag(addr: str) -> str:
    mapping = [
        ("영월", "별마로천문대권"),
        ("평창", "대관령/육백마지기권"),
        ("정선", "함백산/가리왕산권"),
        ("화천", "조경철천문대권"),
        ("양구", "국토정중앙천문대권"),
        ("인제", "점봉산/원대리권"),
        ("양양", "구룡령/법수치권"),
        ("홍천", "팔봉산/오대산자락"),
        ("횡성", "태기산권"),
        ("영양", "국제밤하늘보호공원권"),
        ("영천", "보현산천문대권"),
        ("청송", "주왕산 청정권"),
        ("봉화", "백두대간수목원권"),
        ("단양", "소백산천문대권"),
        ("제천", "월악산 청정권"),
        ("제주", "제주 별빛권"),
        ("서귀포", "한라산/서귀포권"),
        ("가평", "가평/화악산권"),
        ("양평", "중미산천문대권"),
        ("무주", "덕유산 청정권"),
        ("남원", "지리산 청정권"),
        ("산청", "지리산/산청권"),
        ("합천", "황매산 별빛권"),
    ]
    for kw, tag in mapping:
        if kw in addr:
            return tag
    tokens = addr.split()
    return tokens[0] if tokens else "기타 지역"


def _fetch_tour_json(endpoint: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": get_http_user_agent()})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("response", {}).get("body", {}).get("items", "")
    if isinstance(items, dict):
        ilist = items.get("item", [])
        if not isinstance(ilist, list):
            ilist = [ilist]
        return [it for it in ilist if isinstance(it, dict) and it.get("contentid")]
    return []


def _load_raster_lookup(
    store: StorageBackend,
    year: int = 2025,
    raw_key: str | None = None,
) -> tuple[Any, str]:
    """
    Load light pollution raster from raw storage (prefers world{year}.png,
    falls back to asia{year}.png) and return a (lat, lon) -> lp_level lookup function.
    """
    candidate_keys = [raw_key] if raw_key else [
        f"lightpollution/world{year}.png",
        f"lightpollution/asia{year}.png",
        f"light_pollution/world{year}.png",
        f"light_pollution/asia{year}.png",
    ]
    raw_bytes = None
    used_key = ""
    for key in candidate_keys:
        if not key:
            continue
        data = store.get_bytes("raw", key)
        if data is not None:
            raw_bytes = data
            used_key = key
            break

    if raw_bytes is None:
        raise FileNotFoundError(
            f"Light pollution raster not found in raw storage (tried: {candidate_keys})"
        )

    Image.MAX_IMAGE_PIXELS = None
    lp_img = Image.open(io.BytesIO(raw_bytes))
    is_world = "world" in used_key.lower() or lp_img.width >= 36000
    lon_min = -180.0 if is_world else 60.0
    lat_max = 75.0
    ppd = (lp_img.width / 360.0) if is_world else 120.0

    palette = lp_img.getpalette() if lp_img.mode == "P" else None
    palette_levels: list[int] | None = None
    if palette:
        palette_levels = [
            rgb_to_lp_level((palette[i], palette[i + 1], palette[i + 2]))
            for i in range(0, min(256 * 3, len(palette)), 3)
        ]

    def get_lp_value(lat: float, lon: float) -> int:
        x = max(0, min(int(round((lon - lon_min) * ppd)), lp_img.width - 1))
        y = max(0, min(int(round((lat_max - lat) * ppd)), lp_img.height - 1))
        pixel = lp_img.getpixel((x, y))
        if palette_levels is not None and isinstance(pixel, int):
            return palette_levels[pixel] if pixel < len(palette_levels) else 0
        if isinstance(pixel, tuple) and len(pixel) >= 3:
            return rgb_to_lp_level((int(pixel[0]), int(pixel[1]), int(pixel[2])))
        return int(pixel)

    return get_lp_value, used_key


def collect_and_publish_stays(
    service_key: str,
    data_root: str | Path | None = None,
    target_limit: int | None = None,
    year: int = 2025,
    raw_key: str | None = None,
    backend: StorageBackend | None = None,
    max_bortle: int | None = None,
    area_codes: list[int] | None = None,
    page_size: int = 100,
    max_pages_per_area: int = 50,
) -> dict[str, Any]:
    if not service_key:
        raise RuntimeError("TOUR_API_KEY is required to collect stays from KorService2.")

    if backend is not None:
        store = backend
    elif data_root is not None:
        store = LocalStorageBackend(data_root=data_root, url_prefix="/storage")
    else:
        store = get_storage_backend()

    resolved_limit = get_stays_target_limit() if target_limit is None else int(target_limit)
    resolved_max_bortle = get_stays_max_bortle() if max_bortle is None else max(1, min(9, int(max_bortle)))

    if area_codes is not None:
        resolved_areas = [int(c) for c in area_codes]
    else:
        env_areas = get_stays_area_codes()
        resolved_areas = env_areas if env_areas else [code for code, _ in ALL_TOUR_AREAS]

    get_lp_value, raster_key = _load_raster_lookup(store=store, year=year, raw_key=raw_key)

    base_url = get_tour_api_base_url()
    all_items: dict[str, dict[str, Any]] = {}

    for area_code in resolved_areas:
        for page in range(1, max_pages_per_area + 1):
            try:
                page_items = _fetch_tour_json(
                    f"{base_url}/searchStay2",
                    {
                        "serviceKey": service_key,
                        "numOfRows": page_size,
                        "pageNo": page,
                        "MobileOS": "ETC",
                        "MobileApp": "StarlightStay",
                        "_type": "json",
                        "areaCode": area_code,
                    },
                )
            except Exception:
                break

            if not page_items:
                break

            for it in page_items:
                all_items[str(it["contentid"])] = it

            if len(page_items) < page_size:
                break

    if not all_items:
        raise RuntimeError("No accommodation items fetched from TourAPI.")

    evaluated_stays: list[dict[str, Any]] = []
    for it in all_items.values():
        try:
            lat = float(it["mapy"])
            lon = float(it["mapx"])
        except (KeyError, TypeError, ValueError):
            continue

        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (lat == 0.0 and lon == 0.0):
            continue

        title = str(it.get("title", "")).strip()
        if not title:
            continue

        addr = str(it.get("addr1", "")).strip()
        lp_val = get_lp_value(lat, lon)
        bortle_grade, bortle_name = _value_to_bortle(lp_val)

        if bortle_grade > resolved_max_bortle:
            continue

        rounded_lat = round(lat, 6)
        rounded_lon = round(lon, 6)
        naver_urls = build_naver_map_urls(
            title=title,
            lat=rounded_lat,
            lon=rounded_lon,
            addr1=addr,
        )

        evaluated_stays.append(
            {
                "id": str(it.get("contentid")),
                "title": title,
                "addr1": addr,
                "addr2": str(it.get("addr2", "")).strip(),
                "tel": str(it.get("tel", "")).strip(),
                "firstimage": it.get("firstimage", "") or it.get("firstimage2", ""),
                "lat": rounded_lat,
                "lon": rounded_lon,
                "lpValue": lp_val,
                "bortle": bortle_grade,
                "bortleName": bortle_name,
                "regionTag": _classify_region_tag(addr),
                "areacode": str(it.get("areacode", "")),
                "sigungucode": str(it.get("sigungucode", "")),
                "naverMapUrl": naver_urls["naverMapUrl"],
                "naverMapAppUrl": naver_urls["naverMapAppUrl"],
            }
        )

    # Pure Bortle ascending order (bortle ASC, lpValue ASC, title ASC, id ASC)
    evaluated_stays.sort(key=lambda x: (x["bortle"], x["lpValue"], x["title"], x["id"]))

    if resolved_limit > 0:
        selected = evaluated_stays[: min(resolved_limit, len(evaluated_stays))]
    else:
        selected = evaluated_stays

    output_key = get_stays_object_key()
    output_url = store.put_json(
        scope="public",
        key=output_key,
        payload=selected,
        cache_control=CACHE_CONTROL_MUTABLE,
    )

    from db.repository import sync_stays_list, try_sync_to_db

    db_sync = try_sync_to_db(sync_stays_list, selected, lp_eval_year=year)

    return {
        "backend": store.backend_name,
        "rasterKey": raster_key,
        "fetchedRawCount": len(all_items),
        "count": len(selected),
        "maxBortle": resolved_max_bortle,
        "areaCount": len(resolved_areas),
        "outputKey": output_key,
        "outputUrl": output_url,
        "dbSync": db_sync,
    }
