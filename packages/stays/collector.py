"""
TourAPI (KorService2) accommodation collector & Bortle <= 5 raster filter.
Reads world light pollution PNG from raw storage (MinIO / Cloudflare R2 / local)
and publishes refined JSON to public storage via packages.storage.StorageBackend.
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
        get_stays_object_key,
        get_tour_api_base_url,
    )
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
        get_stays_object_key,
        get_tour_api_base_url,
    )
    from storage import (
        CACHE_CONTROL_MUTABLE,
        LocalStorageBackend,
        StorageBackend,
        get_storage_backend,
    )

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
    return 8, "Bortle 8~9 (도심 중심부)"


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
    ]
    for kw, tag in mapping:
        if kw in addr:
            return tag
    return "청정 산간"


def _fetch_tour_json(endpoint: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": get_http_user_agent()})
    with urllib.request.urlopen(req, timeout=10) as resp:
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
    target_limit: int = 100,
    year: int = 2025,
    raw_key: str | None = None,
    backend: StorageBackend | None = None,
) -> dict[str, Any]:
    if not service_key:
        raise RuntimeError("TOUR_API_KEY is required to collect stays from KorService2.")

    if backend is not None:
        store = backend
    elif data_root is not None:
        store = LocalStorageBackend(data_root=data_root, url_prefix="/storage")
    else:
        store = get_storage_backend()

    get_lp_value, raster_key = _load_raster_lookup(store=store, year=year, raw_key=raw_key)

    base_url = get_tour_api_base_url()
    target_areas = [(32, "강원특별자치도"), (35, "경상북도"), (33, "충청북도")]
    keywords = ["캠핑", "펜션", "야영", "글램핑", "휴양림"]

    all_items: dict[str, dict[str, Any]] = {}
    for area_code, _ in target_areas:
        for page in range(1, 4):
            try:
                for it in _fetch_tour_json(
                    f"{base_url}/searchStay2",
                    {
                        "serviceKey": service_key,
                        "numOfRows": 50,
                        "pageNo": page,
                        "MobileOS": "ETC",
                        "MobileApp": "StarlightStay",
                        "_type": "json",
                        "areaCode": area_code,
                    },
                ):
                    all_items[str(it["contentid"])] = it
            except Exception:
                continue

        for kw in keywords:
            try:
                for it in _fetch_tour_json(
                    f"{base_url}/searchKeyword2",
                    {
                        "serviceKey": service_key,
                        "numOfRows": 40,
                        "pageNo": 1,
                        "MobileOS": "ETC",
                        "MobileApp": "StarlightStay",
                        "_type": "json",
                        "areaCode": area_code,
                        "keyword": kw,
                    },
                ):
                    all_items[str(it["contentid"])] = it
            except Exception:
                continue

    if not all_items:
        raise RuntimeError("No accommodation items fetched from TourAPI.")

    bortle5_stays: list[dict[str, Any]] = []
    for it in all_items.values():
        try:
            lat = float(it["mapy"])
            lon = float(it["mapx"])
        except (KeyError, TypeError, ValueError):
            continue

        addr = str(it.get("addr1", "")).strip()
        if any(city in addr for city in ("속초시", "포항시 남구", "강릉시 교동")):
            continue

        lp_val = get_lp_value(lat, lon)
        bortle_rank, bortle_name = _value_to_bortle(lp_val)
        if bortle_rank <= 5:
            bortle5_stays.append(
                {
                    "id": str(it.get("contentid")),
                    "title": str(it.get("title", "")).strip(),
                    "addr1": addr,
                    "addr2": str(it.get("addr2", "")).strip(),
                    "tel": str(it.get("tel", "")).strip(),
                    "firstimage": it.get("firstimage", "") or it.get("firstimage2", ""),
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "lpValue": lp_val,
                    "bortle": bortle_rank,
                    "bortleName": bortle_name,
                    "regionTag": _classify_region_tag(addr),
                    "areacode": str(it.get("areacode", "")),
                    "sigungucode": str(it.get("sigungucode", "")),
                }
            )

    seen_titles: set[str] = set()
    unique_candidates: list[dict[str, Any]] = []
    for s in bortle5_stays:
        base_title = s["title"].split("(")[0].strip()
        if base_title in seen_titles:
            continue
        seen_titles.add(base_title)
        unique_candidates.append(s)

    unique_candidates.sort(
        key=lambda x: (0 if x["firstimage"] else 1, x["bortle"], x["lpValue"], x["title"])
    )
    selected = unique_candidates[: min(target_limit, len(unique_candidates))]

    output_key = get_stays_object_key()
    output_url = store.put_json(
        scope="public",
        key=output_key,
        payload=selected,
        cache_control=CACHE_CONTROL_MUTABLE,
    )

    return {
        "backend": store.backend_name,
        "rasterKey": raster_key,
        "count": len(selected),
        "outputKey": output_key,
        "outputUrl": output_url,
    }
