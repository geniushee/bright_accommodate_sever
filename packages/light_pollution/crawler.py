"""
Crawler & downloader for David Lorenz's Light Pollution Atlas
(https://djlorenz.github.io/astronomy/lp/).

Finds and downloads the borderless, full-resolution (1/120 deg, 43200x16800)
world map PNG (or ZIP containing the PNG) and stores it in the raw storage scope.
"""

from __future__ import annotations

import io
import os
import re
import struct
import sys
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

try:
    from settings import get_http_user_agent, get_lp_atlas_index_url
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import get_http_user_agent, get_lp_atlas_index_url

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class _HrefExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attr_map = dict(attrs)
            href = attr_map.get("href")
            if href:
                self._current_href = href.strip()
                self._current_text = []

    def handle_data(self, data: str) -> None:
        if self._current_href is not None:
            self._current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._current_href is not None:
            text = " ".join("".join(self._current_text).split())
            self.links.append((self._current_href, text))
            self._current_href = None
            self._current_text = []


def is_borderless_fullres_world_filename(filename: str, year: int) -> bool:
    """
    Returns True if filename matches the borderless full-resolution world map
    for the given year (e.g. 'world2025.png' or 'world2025.zip'), and explicitly
    excludes bordered ('world2025B.png') or reduced-resolution ('_low', '_med') variants.
    """
    base = filename.rsplit("/", 1)[-1]
    lower = base.lower()
    if not (lower.endswith(".png") or lower.endswith(".zip")):
        return False

    stem = lower[:-4]
    # Reject bordered ('B' suffix), low/medium resolution, or regional files
    if re.search(r"(low|med|medium|small|thumb|1_40|40)", stem):
        return False
    if re.fullmatch(rf"world{year}[a-z_-]*b", stem):
        return False

    return stem in (f"world{year}", f"world_{year}", f"world{year}a")


def find_world_map_url_in_html(
    html: str,
    base_url: str,
    year: int,
) -> str | None:
    """Parse atlas HTML page and select the borderless full-resolution world map URL."""
    parser = _HrefExtractor()
    parser.feed(html)

    png_candidates: list[str] = []
    zip_candidates: list[str] = []

    for href, _text in parser.links:
        abs_url = urllib.parse.urljoin(base_url, href)
        path = urllib.parse.urlparse(abs_url).path
        if is_borderless_fullres_world_filename(path, year):
            if path.lower().endswith(".png"):
                png_candidates.append(abs_url)
            elif path.lower().endswith(".zip"):
                zip_candidates.append(abs_url)

    if png_candidates:
        return png_candidates[0]
    if zip_candidates:
        return zip_candidates[0]
    return None


def _http_get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": get_http_user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _extract_png_from_zip(zip_bytes: bytes, year: int) -> bytes:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        for name in names:
            if is_borderless_fullres_world_filename(name, year) and name.lower().endswith(".png"):
                return zf.read(name)
        pngs = [n for n in names if n.lower().endswith(".png") and not re.search(r"b\.png$", n.lower())]
        if pngs:
            return zf.read(pngs[0])
    raise RuntimeError(f"No borderless world PNG found inside downloaded ZIP for year {year}.")


def inspect_png_header(png_bytes: bytes) -> dict[str, int]:
    """Read PNG IHDR metadata without decoding the full 43200x16800 raster."""
    if len(png_bytes) < 26 or png_bytes[:8] != PNG_SIGNATURE:
        raise ValueError("Downloaded data is not a valid PNG file.")
    width, height, bit_depth, color_type = struct.unpack(">IIBB", png_bytes[16:26])
    return {
        "width": width,
        "height": height,
        "bitDepth": bit_depth,
        "colorType": color_type,
    }


def resolve_world_map_url(
    year: int = 2025,
    index_url: str | None = None,
    source_url: str | None = None,
) -> str:
    """
    Resolve the download URL for the borderless full-resolution world map.
    1. If source_url is explicitly provided, return it directly.
    2. Otherwise crawl index_url (or LP_ATLAS_INDEX_URL env) and match the borderless world{year}.png / .zip link.
    3. Fallback to canonical directory paths relative to index_url if not found in index HTML.
    """
    if source_url:
        return source_url.strip()

    resolved_index = (index_url or "").strip() or get_lp_atlas_index_url()

    try:
        html = _http_get(resolved_index, timeout=30).decode("utf-8", errors="ignore")
        discovered = find_world_map_url_in_html(html, resolved_index, year)
        if discovered:
            return discovered
    except Exception:
        pass

    base = resolved_index.rstrip("/")
    parent = base.rsplit("/", 1)[0]
    candidates = [
        f"{parent}/lp{year}/world{year}.png",
        f"{base}/world{year}.png",
        f"{parent}/lp{year}/world{year}.zip",
    ]
    for url in candidates:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": get_http_user_agent()})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status == 200:
                    return url
        except Exception:
            continue

    raise RuntimeError(
        f"Could not locate borderless full-resolution world{year}.png from {resolved_index}. "
        "Provide an explicit source_url if the upstream URL layout changed."
    )


def download_world_light_pollution_png(
    year: int = 2025,
    index_url: str | None = None,
    source_url: str | None = None,
    require_full_res: bool = True,
    timeout: int = 180,
) -> tuple[bytes, dict[str, Any]]:
    """
    Download borderless world light pollution PNG (auto-extracting ZIP if needed)
    and verify PNG header & full-resolution (43200x16800) dimensions.
    """
    resolved_url = resolve_world_map_url(year=year, index_url=index_url, source_url=source_url)
    payload = _http_get(resolved_url, timeout=timeout)

    if resolved_url.lower().endswith(".zip") or payload[:4] == b"PK\x03\x04":
        png_bytes = _extract_png_from_zip(payload, year=year)
    else:
        png_bytes = payload

    info = inspect_png_header(png_bytes)
    if require_full_res and (info["width"] != 43200 or info["height"] != 16800):
        raise ValueError(
            f"Expected full-resolution 1/120 deg world PNG (43200x16800), "
            f"got {info['width']}x{info['height']} from {resolved_url}"
        )

    meta = {
        "year": year,
        "sourceUrl": resolved_url,
        "sizeBytes": len(png_bytes),
        **info,
    }
    return png_bytes, meta
