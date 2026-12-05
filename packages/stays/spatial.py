"""
Spatial search service for Bortle <= 5 clean stays.
Reads refined stays JSON from public/stays/bortle5_stays_100.json (with mtime cache)
so FastAPI works seamlessly even when /data/public is mounted read-only (:ro).
"""

import json
import math
import sys
import time
from pathlib import Path
from typing import Any

try:
    from settings import get_stays_object_key
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import get_stays_object_key

REGION_CENTROIDS: dict[str, tuple[float, float, str]] = {
    "32_1": (37.7519, 128.8760, "강릉시"),
    "32_2": (38.3806, 128.4678, "고성군"),
    "32_4": (37.4499, 129.1652, "삼척시"),
    "32_6": (38.1054, 128.0016, "양구군"),
    "32_7": (38.0754, 128.6189, "양양군"),
    "32_8": (37.1837, 128.4619, "영월군"),
    "32_10": (38.0697, 128.1704, "인제군"),
    "32_11": (37.3806, 128.6608, "정선군"),
    "32_12": (38.1468, 127.3134, "철원군"),
    "32_14": (37.1641, 128.9856, "태백시"),
    "32_15": (37.3705, 128.3903, "평창군"),
    "32_16": (37.6972, 127.8887, "홍천군"),
    "32_17": (38.1062, 127.7082, "화천군"),
    "32_18": (37.4918, 127.9853, "횡성군"),
    "35_14": (36.6579, 129.1126, "영양군"),
    "35_15": (35.9733, 128.9385, "영천시"),
    "35_16": (36.9936, 129.4003, "울진군"),
    "35_17": (37.4844, 130.9057, "울릉군"),
    "35_18": (36.4364, 129.0573, "청송군"),
    "35_20": (36.8931, 128.7325, "봉화군"),
    "33_3": (36.9846, 128.3655, "단양군"),
    "33_7": (37.1326, 128.1913, "제천시"),
}

_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def load_stays_cached(stays_json_path: Path) -> list[dict[str, Any]]:
    if not stays_json_path.exists():
        return []
    mtime = stays_json_path.stat().st_mtime
    key = str(stays_json_path)
    cached = _CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]

    data = json.loads(stays_json_path.read_text(encoding="utf-8"))
    _CACHE[key] = (mtime, data)
    return data


_BACKEND_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def load_stays_from_backend(
    backend: Any,
    key: str | None = None,
    ttl_seconds: float = 60.0,
) -> list[dict[str, Any]]:
    """Load stays JSON from a StorageBackend with TTL caching (or mtime cache for local)."""
    resolved_key = key or get_stays_object_key()
    if getattr(backend, "backend_name", None) == "local" and hasattr(backend, "public_root"):
        return load_stays_cached(Path(backend.public_root) / resolved_key)

    cache_key = f"{getattr(backend, 'backend_name', 'unknown')}:{resolved_key}"
    now = time.monotonic()
    cached = _BACKEND_CACHE.get(cache_key)
    if cached and (now - cached[0]) < ttl_seconds:
        return cached[1]

    data = backend.get_json("public", resolved_key)
    stays = data if isinstance(data, list) else []
    _BACKEND_CACHE[cache_key] = (now, stays)
    return stays


def calculate_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r_earth = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(d_lon / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(r_earth * c, 1)


def get_top_nearest_stays(
    stays: list[dict[str, Any]],
    center_lat: float,
    center_lon: float,
    limit: int = 10,
    max_bortle: int = 5,
) -> list[dict[str, Any]]:
    filtered = [s for s in stays if int(s.get("bortle", 9)) <= max_bortle]
    if not filtered:
        return []

    region_distances = sorted(
        REGION_CENTROIDS.items(),
        key=lambda item: calculate_distance_km(center_lat, center_lon, item[1][0], item[1][1]),
    )
    nearest_region_keys = {code_key for code_key, _ in region_distances[:4]}

    candidates = [
        s
        for s in filtered
        if f"{s.get('areacode', '')}_{s.get('sigungucode', '')}" in nearest_region_keys
    ]
    if len(candidates) < limit:
        candidates = filtered

    with_dist = [
        {
            **s,
            "distanceKm": calculate_distance_km(
                center_lat, center_lon, float(s["lat"]), float(s["lon"])
            ),
        }
        for s in candidates
    ]
    with_dist.sort(key=lambda s: s["distanceKm"])
    return with_dist[:limit]
