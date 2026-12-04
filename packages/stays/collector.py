"""
TourAPI (KorService2) accommodation collector & Bortle <= 5 raster filter.
Follows SatelliteStorage's atomic write pattern (.tmp.{pid} -> os.replace).
"""

import os
import json
from pathlib import Path
from typing import Any
import urllib.request
import urllib.parse
from PIL import Image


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
    req = urllib.request.Request(url, headers={"User-Agent": "StarlightStay-Batch/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("response", {}).get("body", {}).get("items", "")
    if isinstance(items, dict):
        ilist = items.get("item", [])
        if not isinstance(ilist, list):
            ilist = [ilist]
        return [it for it in ilist if isinstance(it, dict) and it.get("contentid")]
    return []


def collect_and_publish_stays(
    service_key: str,
    data_root: str | Path,
    target_limit: int = 100,
) -> dict[str, Any]:
    if not service_key:
        raise RuntimeError("TOUR_API_KEY is required to collect stays from KorService2.")

    root = Path(data_root)
    asia_path = root / "raw" / "light_pollution" / "asia2025.png"
    if not asia_path.exists():
        raise FileNotFoundError(f"Light pollution raster not found: {asia_path}")

    Image.MAX_IMAGE_PIXELS = None
    lp_img = Image.open(asia_path)

    def get_lp_value(lat: float, lon: float) -> int:
        x = max(0, min(int(round((lon - 60.0) * 120.0)), lp_img.width - 1))
        y = max(0, min(int(round((75.0 - lat) * 120.0)), lp_img.height - 1))
        val = lp_img.getpixel((x, y))
        return int(val) if isinstance(val, int) else int(val[0])

    base_url = "https://apis.data.go.kr/B551011/KorService2"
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

    out_dir = root / "public" / "stays"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "bortle5_stays_100.json"
    tmp_file = out_dir / f"bortle5_stays_100.json.tmp.{os.getpid()}"

    tmp_file.write_text(json.dumps(selected, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_file, out_file)

    return {"count": len(selected), "outputPath": str(out_file)}
