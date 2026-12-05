"""
Client for KMA (Korea Meteorological Administration) GEO-KOMPSAT-2A satellite imagery.
Supports OpenAPI query with direct repository fallback.
Raises RuntimeError on errors.
"""

import re
import json
import sys
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    from settings import (
        get_http_user_agent,
        get_kma_api_endpoint,
        get_kma_repo_base_url,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import (
        get_http_user_agent,
        get_kma_api_endpoint,
        get_kma_repo_base_url,
    )


def extract_url_and_time(item_dict: dict) -> tuple[str, str]:
    """Extract image URL and observation time string from KMA API response item."""
    files = (
        item_dict.get("satImgC-file")
        or item_dict.get("satImgC_file")
        or item_dict.get("file-path")
        or item_dict.get("img-url")
        or item_dict.get("filePath")
    )

    img_url = ""
    if isinstance(files, list):
        for f in files:
            if isinstance(f, str) and (f.startswith("http://") or f.startswith("https://")):
                img_url = f
                if f.endswith(".png") and not f.endswith(".srv.png"):
                    break
        if not img_url and len(files) > 0 and isinstance(files[0], str):
            img_url = files[0]
    elif isinstance(files, str):
        img_url = files.strip()

    obs_time_str = str(
        item_dict.get("obs-time")
        or item_dict.get("obsTime")
        or item_dict.get("tm")
        or ""
    )
    return img_url, obs_time_str


def parse_timestamp_from_url(img_url: str) -> datetime | None:
    match = re.search(r"(\d{12})\.png", img_url)
    if match:
        utc_str = match.group(1)
        return datetime.strptime(utc_str, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    return None


def fetch_direct_from_kma_repository(
    area: str = "ko",
    data_type: str = "ir105",
) -> tuple[bytes, datetime, str]:
    now = datetime.now(timezone.utc)
    base_minute = (now.minute // 10) * 10
    current_slot = now.replace(minute=base_minute, second=0, microsecond=0)
    area_code = area.upper()

    repo_base = get_kma_repo_base_url()
    user_agent = get_http_user_agent()

    for offset_slots in range(0, 12):
        slot = current_slot - timedelta(minutes=offset_slots * 10)
        ts = slot.strftime("%Y%m%d%H%M")
        url = f"{repo_base}/{area_code}/gk2a_ami_le1b_{data_type}_{area.lower()}020lc_{ts}.png"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": user_agent})
            with urllib.request.urlopen(req, timeout=4) as r:
                data = r.read()
                if len(data) > 100000:
                    return data, slot, url
        except Exception:
            continue

    raise RuntimeError("최신 천리안 2A호 위성 영상을 다운로드할 수 없습니다.")


def fetch_gk2a_image_data(
    service_key: str,
    area: str = "ko",
    data_type: str = "ir105",
) -> tuple[bytes, datetime, str]:
    """
    Fetches raw GK2A satellite image bytes, observation datetime (UTC), and source URL.
    Raises RuntimeError if neither API nor repository is accessible.
    """
    if not service_key:
        # Fallback to direct repo if no key provided
        return fetch_direct_from_kma_repository(area, data_type)

    endpoint = get_kma_api_endpoint()
    user_agent = get_http_user_agent()
    now_utc = datetime.now(timezone.utc)
    time_str = now_utc.strftime("%Y%m%d")

    params = {
        "serviceKey": service_key,
        "pageNo": "1",
        "numOfRows": "10",
        "dataType": "JSON",
        "sat": "gk2a",
        "data": data_type,
        "area": area,
        "time": time_str,
    }

    req_url = f"{endpoint}?{urllib.parse.urlencode(params)}"
    img_url = ""

    try:
        req = urllib.request.Request(req_url, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp_data = resp.read()

        data = json.loads(resp_data.decode("utf-8"))
        items = (
            data.get("response", {})
            .get("body", {})
            .get("items", {})
            .get("item", [])
        )
        if isinstance(items, dict):
            items = [items]

        if items:
            latest = items[-1]
            img_url, _ = extract_url_and_time(latest)
    except Exception:
        img_url = ""

    if not img_url:
        return fetch_direct_from_kma_repository(area, data_type)

    req = urllib.request.Request(img_url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = resp.read()

    obs_dt = parse_timestamp_from_url(img_url)
    if obs_dt is None:
        now = datetime.now(timezone.utc)
        obs_dt = now.replace(minute=(now.minute // 10) * 10, second=0, microsecond=0)

    return data, obs_dt, img_url
