"""
Client for KMA (Korea Meteorological Administration) GEO-KOMPSAT-2A (GK2A) satellite imagery.
Supports OpenAPI query (SatlitImgInfoService/getInsightSatlit) with direct repository fallback.
Handles 10-minute UTC observation slots for both East Asia ('ea') and Korea ('ko') areas.
Raises RuntimeError on unrecoverable errors.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

try:
    from settings import (
        get_http_user_agent,
        get_kma_api_endpoint,
        get_kma_repo_base_url,
        get_kma_service_key,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import (
        get_http_user_agent,
        get_kma_api_endpoint,
        get_kma_repo_base_url,
        get_kma_service_key,
    )

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
KST = timezone(timedelta(hours=9))
_URL_RE = re.compile(r"https?://[^\s,'\"\[\]]+\.png(?:\?[^\s,'\"\[\]]*)?", re.IGNORECASE)
# Direct KMA repository serves high-res '.srv.png' and thumbnail '.thn.png';
# bare '.png' frequently returns an HTML 404 page with HTTP 200.
_REPO_SUFFIX_CANDIDATES: tuple[str, ...] = (".srv.png", ".png", ".thn.png")


def _mask_service_key(url: str) -> str:
    """Mask serviceKey query value before writing URLs to logs."""
    return re.sub(r"(serviceKey=)[^&]+", r"\1***", url)


def _preview_non_png(data: bytes) -> str:
    """Return a short single-line preview of an unexpected non-PNG response body."""
    snippet = data[:120].decode("utf-8", errors="replace").replace("\r", " ").replace("\n", " ").strip()
    return f"len={len(data)}B, head={snippet!r}"


def round_down_10min(dt: datetime | None = None) -> datetime:
    """Return a UTC datetime rounded down to the nearest 10-minute slot (00, 10, ..., 50)."""
    if dt is None:
        base = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        base = dt.replace(tzinfo=timezone.utc)
    else:
        base = dt.astimezone(timezone.utc)
    return base.replace(minute=(base.minute // 10) * 10, second=0, microsecond=0)


def parse_timestamp_from_url(img_url: str) -> datetime | None:
    """Extract UTC observation datetime from a GK2A image URL containing YYYYMMDDHHMM."""
    match = re.search(r"(\d{12})(?:\.[a-z0-9]+)*\.png", img_url, re.IGNORECASE)
    if match:
        utc_str = match.group(1)
        return datetime.strptime(utc_str, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    return None


def extract_candidate_urls(item_dict: dict[str, Any]) -> list[str]:
    """
    Extract all candidate PNG URLs from a KMA getInsightSatlit response item.
    Handles both list payloads and stringified array payloads like "[url1, url2]".
    """
    files = (
        item_dict.get("satImgC-file")
        or item_dict.get("satImgC_file")
        or item_dict.get("file-path")
        or item_dict.get("img-url")
        or item_dict.get("filePath")
    )

    urls: list[str] = []
    if isinstance(files, list):
        for entry in files:
            if isinstance(entry, str):
                found = _URL_RE.findall(entry)
                if found:
                    urls.extend(found)
                elif entry.strip().startswith(("http://", "https://")):
                    urls.append(entry.strip())
    elif isinstance(files, str):
        found = _URL_RE.findall(files)
        if found:
            urls.extend(found)
        else:
            cleaned = files.strip().strip("[]").strip()
            if cleaned.startswith(("http://", "https://")):
                urls.append(cleaned)

    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for u in urls:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


def _url_quality_rank(url: str) -> int:
    """Higher rank is preferred: full-resolution .png over .srv.png / .thn.png."""
    lower = url.lower()
    if lower.endswith(".thn.png"):
        return 0
    if lower.endswith(".srv.png"):
        return 1
    return 2


def select_target_url(
    urls: list[str],
    target_time: datetime | None = None,
    allow_older_fallback: bool = True,
) -> tuple[str, datetime | None]:
    """
    Pick the best matching GK2A image URL from a candidate list.
    - When target_time is provided:
        1) Prefer exact 10-minute UTC slot match.
        2) If not found and allow_older_fallback=True, pick the latest slot <= target_time.
    - When target_time is None:
        Pick the latest timestamped URL (preferring full-res PNG over .srv.png).
    """
    if not urls:
        return "", None

    target_slot = round_down_10min(target_time) if target_time is not None else None
    parsed: list[tuple[datetime | None, int, str]] = [
        (parse_timestamp_from_url(u), _url_quality_rank(u), u) for u in urls
    ]

    if target_slot is not None:
        exact = [entry for entry in parsed if entry[0] == target_slot]
        if exact:
            exact.sort(key=lambda e: e[1], reverse=True)
            return exact[0][2], exact[0][0]

        if not allow_older_fallback:
            return "", None

        older = [entry for entry in parsed if entry[0] is not None and entry[0] <= target_slot]
        if older:
            older.sort(key=lambda e: (e[0], e[1]), reverse=True)
            return older[0][2], older[0][0]

        # Never fall through to a future slot (> target_slot) when target_time was requested.
        return "", None

    timestamped = [entry for entry in parsed if entry[0] is not None]
    if timestamped:
        timestamped.sort(key=lambda e: (e[0], e[1]), reverse=True)
        return timestamped[0][2], timestamped[0][0]

    parsed.sort(key=lambda e: e[1], reverse=True)
    return parsed[0][2], None


def extract_url_and_time(item_dict: dict[str, Any]) -> tuple[str, str]:
    """Extract latest image URL and observation time string from KMA API response item."""
    candidates = extract_candidate_urls(item_dict)
    img_url, _ = select_target_url(candidates, target_time=None)
    obs_time_str = str(
        item_dict.get("obs-time")
        or item_dict.get("obsTime")
        or item_dict.get("tm")
        or ""
    )
    return img_url, obs_time_str


def _build_kma_query_url(
    endpoint: str,
    service_key: str,
    area: str,
    data_type: str,
    time_str: str,
    sat: str = "G2",
) -> str:
    """
    Build KMA getInsightSatlit query URL safely without double-encoding
    already percent-encoded service keys.
    KMA official satellite code for GK2A is 'G2'.
    """
    params = {
        "pageNo": "1",
        "numOfRows": "10",
        "dataType": "JSON",
        "sat": sat,
        "data": data_type.lower(),
        "area": area.lower(),
        "time": time_str,
    }
    encoded_rest = urllib.parse.urlencode(params)
    key_part = service_key if "%" in service_key else urllib.parse.quote(service_key, safe="")
    return f"{endpoint}?serviceKey={key_part}&{encoded_rest}"


def _default_bytes_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _is_valid_png(data: bytes, min_bytes: int = 1024) -> bool:
    return len(data) >= min_bytes and data[:8] == PNG_SIGNATURE


def build_kma_repository_url(
    slot_utc: datetime,
    area: str = "ea",
    data_type: str = "ir105",
    repo_base_url: str | None = None,
    suffix: str = ".png",
) -> str:
    """Construct the direct KMA repository URL for a 10-minute GK2A PNG frame."""
    repo_base = (repo_base_url or get_kma_repo_base_url()).rstrip("/")
    slot = round_down_10min(slot_utc)
    ts = slot.strftime("%Y%m%d%H%M")
    area_lower = area.lower()
    area_upper = area.upper()
    norm_suffix = suffix if suffix.startswith(".") else f".{suffix}"
    return f"{repo_base}/{area_upper}/gk2a_ami_le1b_{data_type.lower()}_{area_lower}020lc_{ts}{norm_suffix}"


def fetch_direct_from_kma_repository(
    area: str = "ea",
    data_type: str = "ir105",
    target_time: datetime | None = None,
    max_fallback_slots: int = 12,
    repo_base_url: str | None = None,
    timeout: int = 10,
    bytes_fetcher: Callable[[str, dict[str, str], int], bytes] | None = None,
) -> tuple[bytes, datetime, str]:
    """
    Download a 10-minute GK2A PNG directly from KMA's public repository.
    Tries `.srv.png` -> `.png` -> `.thn.png` for each 10-minute slot, walking
    backward up to `max_fallback_slots` if the requested slot is not yet published.
    """
    current_slot = round_down_10min(target_time)
    user_agent = get_http_user_agent()
    headers = {"User-Agent": user_agent}
    fetcher = bytes_fetcher or _default_bytes_fetcher
    attempts = max(1, int(max_fallback_slots))
    diagnostics: list[str] = []

    for offset_slots in range(0, attempts):
        slot = current_slot - timedelta(minutes=offset_slots * 10)
        for suffix in _REPO_SUFFIX_CANDIDATES:
            url = build_kma_repository_url(
                slot_utc=slot,
                area=area,
                data_type=data_type,
                repo_base_url=repo_base_url,
                suffix=suffix,
            )
            try:
                data = fetcher(url, headers, timeout)
                if _is_valid_png(data, min_bytes=10000):
                    logger.info(
                        "[KMA Direct Repo] Downloaded valid PNG: slot=%sZ, suffix=%s, size=%dB, url=%s",
                        slot.strftime("%Y%m%d%H%M"),
                        suffix,
                        len(data),
                        url,
                    )
                    return data, slot, url
                reason = f"{suffix}: non-PNG ({_preview_non_png(data)})"
                diagnostics.append(f"{slot.strftime('%H%M')}Z {reason}")
                logger.warning("[KMA Direct Repo] Invalid PNG response for %s -> %s", url, reason)
            except Exception as exc:
                reason = f"{suffix}: {type(exc).__name__}({exc})"
                diagnostics.append(f"{slot.strftime('%H%M')}Z {reason}")
                logger.warning("[KMA Direct Repo] Request failed for %s -> %s", url, reason)

    diag_tail = "; ".join(diagnostics[-6:]) if diagnostics else "no attempts recorded"
    raise RuntimeError(
        f"천리안 2A호 위성 영상({area}/{data_type}, 기준={current_slot.strftime('%Y%m%d%H%M')}Z)을 "
        f"다운로드할 수 없습니다. [DirectRepo: {diag_tail}]"
    )


def fetch_gk2a_image_data(
    service_key: str | None = None,
    area: str = "ea",
    data_type: str = "ir105",
    target_time: datetime | None = None,
    allow_fallback_slots: bool | None = None,
    max_fallback_slots: int = 12,
    api_endpoint: str | None = None,
    repo_base_url: str | None = None,
    timeout: int = 15,
    bytes_fetcher: Callable[[str, dict[str, str], int], bytes] | None = None,
) -> tuple[bytes, datetime, str]:
    """
    Fetch raw GK2A satellite image bytes, observation datetime (UTC), and source URL.
    1. Queries KMA OpenAPI (SatlitImgInfoService/getInsightSatlit) when service_key is set.
    2. Selects the exact 10-minute UTC slot when target_time is specified
       (defaults allow_fallback_slots=False for explicit target_time, True when latest is requested).
    3. Falls back to direct KMA repository if OpenAPI fails or returns no matching URL.
    Raises RuntimeError if neither OpenAPI nor direct repository yields a valid PNG.
    """
    resolved_key = (service_key if service_key is not None else get_kma_service_key()).strip()
    target_slot = round_down_10min(target_time) if target_time is not None else None
    effective_fallback = (target_slot is None) if allow_fallback_slots is None else bool(allow_fallback_slots)
    fallback_slots = max_fallback_slots if effective_fallback else 1
    fetcher = bytes_fetcher or _default_bytes_fetcher

    if not resolved_key:
        logger.info(
            "[KMA Client] KMA_SERVICE_KEY not set; using direct repository (target=%s, fallback_slots=%d)",
            target_slot.strftime("%Y%m%d%H%M%Z") if target_slot else "latest",
            fallback_slots,
        )
        return fetch_direct_from_kma_repository(
            area=area,
            data_type=data_type,
            target_time=target_slot,
            max_fallback_slots=fallback_slots,
            repo_base_url=repo_base_url,
            timeout=timeout,
            bytes_fetcher=fetcher,
        )

    endpoint = api_endpoint or get_kma_api_endpoint()
    headers = {"User-Agent": get_http_user_agent()}

    # KMA getInsightSatlit `time` parameter uses KST date (YYYYMMDD).
    # Query KST date first, and if near UTC/KST midnight boundary also try UTC date.
    ref_utc = target_slot or round_down_10min()
    candidate_dates = [ref_utc.astimezone(KST).strftime("%Y%m%d")]
    utc_date = ref_utc.strftime("%Y%m%d")
    if utc_date not in candidate_dates:
        candidate_dates.append(utc_date)

    all_urls: list[str] = []
    for time_str in candidate_dates:
        req_url = _build_kma_query_url(
            endpoint=endpoint,
            service_key=resolved_key,
            area=area,
            data_type=data_type,
            time_str=time_str,
        )
        try:
            resp_data = fetcher(req_url, headers, min(timeout, 10))
            payload = json.loads(resp_data.decode("utf-8"))
            header = payload.get("response", {}).get("header", {})
            result_code = header.get("resultCode")
            result_msg = header.get("resultMsg")
            items = (
                payload.get("response", {})
                .get("body", {})
                .get("items", {})
                .get("item", [])
            )
            if isinstance(items, dict):
                items = [items]
            extracted_count = 0
            for item in items:
                if isinstance(item, dict):
                    urls = extract_candidate_urls(item)
                    extracted_count += len(urls)
                    all_urls.extend(urls)
            logger.info(
                "[KMA OpenAPI] date=%s, resultCode=%s, resultMsg=%s, extractedUrls=%d",
                time_str,
                result_code,
                result_msg,
                extracted_count,
            )
        except Exception as exc:
            logger.warning(
                "[KMA OpenAPI] Query failed (date=%s, url=%s): %s(%s)",
                time_str,
                _mask_service_key(req_url),
                type(exc).__name__,
                exc,
            )
            continue

    img_url, parsed_obs = select_target_url(
        all_urls,
        target_time=target_slot,
        allow_older_fallback=effective_fallback,
    )

    if img_url:
        try:
            data = fetcher(img_url, headers, timeout)
            if _is_valid_png(data):
                obs_dt = parsed_obs or parse_timestamp_from_url(img_url) or round_down_10min(target_slot)
                logger.info(
                    "[KMA OpenAPI] Downloaded valid PNG: obs=%sZ, size=%dB, url=%s",
                    obs_dt.strftime("%Y%m%d%H%M"),
                    len(data),
                    img_url,
                )
                return data, obs_dt, img_url
            logger.warning(
                "[KMA OpenAPI] Selected URL returned non-PNG (%s): url=%s; falling back to direct repo",
                _preview_non_png(data),
                img_url,
            )
        except Exception as exc:
            logger.warning(
                "[KMA OpenAPI] Failed to download selected URL (%s): %s(%s); falling back to direct repo",
                img_url,
                type(exc).__name__,
                exc,
            )
    else:
        parsed_times = [t for t in (parse_timestamp_from_url(u) for u in all_urls) if t is not None]
        latest_avail = max(parsed_times).strftime("%Y%m%d%H%MZ") if parsed_times else "none"
        logger.warning(
            "[KMA OpenAPI] No matching URL for target=%s (allow_fallback=%s, total_urls=%d, latest_available=%s); "
            "falling back to direct repo",
            target_slot.strftime("%Y%m%d%H%MZ") if target_slot else "latest",
            effective_fallback,
            len(all_urls),
            latest_avail,
        )

    return fetch_direct_from_kma_repository(
        area=area,
        data_type=data_type,
        target_time=target_slot,
        max_fallback_slots=fallback_slots,
        repo_base_url=repo_base_url,
        timeout=timeout,
        bytes_fetcher=fetcher,
    )
