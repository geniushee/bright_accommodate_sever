"""
Naver Map web landing URL & mobile app deep link builder for stays.
"""

from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

try:
    from settings import get_naver_map_app_name
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import get_naver_map_app_name


def _extract_sigungu_prefix(addr1: str | None) -> str:
    """Extract the 2nd administrative token (시/군/구) from Korean road/jibun address."""
    if not addr1:
        return ""
    tokens = addr1.strip().split()
    if len(tokens) >= 2:
        return tokens[1]
    return tokens[0] if tokens else ""


def _build_search_query(title: str, addr1: str | None) -> str:
    clean_title = (title or "").strip()
    sigungu = _extract_sigungu_prefix(addr1)
    if not sigungu:
        return clean_title
    stem = sigungu.rstrip("시군구")
    if sigungu in clean_title or (len(stem) >= 2 and stem in clean_title):
        return clean_title
    return f"{sigungu} {clean_title}".strip()


def build_naver_map_urls(
    *,
    title: str,
    lat: float,
    lon: float,
    addr1: str | None = None,
    naver_place_id: str | None = None,
    app_name: str | None = None,
) -> dict[str, str]:
    """
    Build Naver Map landing URLs for a stay:
    - naverMapUrl: Web landing URL (direct place entry if naver_place_id is set,
      otherwise Naver Map /p/search/{query} URL).
    - naverMapAppUrl: Mobile app deep link using exact coordinates (nmap://place).
    """
    clean_title = (title or "").strip()
    resolved_app_name = (app_name or get_naver_map_app_name()).strip() or "com.starlightstay"

    if naver_place_id and str(naver_place_id).strip():
        web_url = f"https://map.naver.com/p/entry/place/{urllib.parse.quote(str(naver_place_id).strip())}"
    else:
        query = _build_search_query(clean_title, addr1) or f"{lat:.6f},{lon:.6f}"
        web_url = f"https://map.naver.com/p/search/{urllib.parse.quote(query)}"

    app_url = (
        f"nmap://place?lat={float(lat):.6f}&lng={float(lon):.6f}"
        f"&name={urllib.parse.quote(clean_title)}"
        f"&appname={urllib.parse.quote(resolved_app_name)}"
    )

    return {
        "naverMapUrl": web_url,
        "naverMapAppUrl": app_url,
    }
