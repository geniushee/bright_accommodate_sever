"""
NASA LAADS DAAC API v2 client for discovering and downloading VNP46A3 HDF5 granules.

Reference:
  https://ladsweb.modaps.eosdis.nasa.gov/tools-and-services/api-v2/quick-start-guide/

Endpoints used:
  - Discovery: GET /api/v2/content/details
      ?products=VNP46A3
      &temporalRanges=YYYY-MM-DD..YYYY-MM-DD
      &regions=[BBOX]W<west> N<north> E<east> S<south>
      &archiveSets=<collection>  (optional, e.g. 5200)
  - Download:  GET <downloadsLink>  (or /api/v2/content/archives/<filename>)
      Headers:
        Authorization: Bearer <NASA_EARTHDATA_TOKEN>
        X-Requested-With: XMLHttpRequest
"""

from __future__ import annotations

import calendar
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

try:
    from settings import (
        get_http_user_agent,
        get_laads_api_base_url,
        get_laads_api_token,
        get_vnp46a3_archive_set,
        get_vnp46a3_bounds,
        get_vnp46a3_default_month,
        get_vnp46a3_default_year,
        get_vnp46a3_product,
    )
except ImportError:
    _packages_dir = str(Path(__file__).resolve().parent.parent)
    if _packages_dir not in sys.path:
        sys.path.insert(0, _packages_dir)
    from settings import (
        get_http_user_agent,
        get_laads_api_base_url,
        get_laads_api_token,
        get_vnp46a3_archive_set,
        get_vnp46a3_bounds,
        get_vnp46a3_default_month,
        get_vnp46a3_default_year,
        get_vnp46a3_product,
    )

HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"
DEFAULT_REGION = "east_asia"

# Named regional bounding-box presets: (lat_min, lat_max, lon_min, lon_max)
# Aligned to NASA Black Marble 10°x10° linear lat/lon tile grid.
REGION_PRESETS: dict[str, tuple[int, int, int, int]] = {
    "east_asia": (20, 50, 100, 150),        # China, Korea, Japan, Taiwan, Mongolia (h28..h32, v04..v06)
    "korea": (30, 40, 120, 130),            # Korean Peninsula (h30v05)
    "japan": (30, 50, 120, 150),            # Korea + Japan archipelago (h30..h32, v04..v05)
    "southeast_asia": (-10, 20, 90, 140),   # Southeast Asia (h27..h31, v07..v09)
    "global": (-60, 70, -180, 180),         # Global populated latitudes (h00..h35, v02..v14)
}

_VNP46_FILENAME_RE = re.compile(
    r"^(?P<product>VNP46A\d+)\.A(?P<year>\d{4})(?P<doy>\d{3})\."
    r"h(?P<h>\d{2})v(?P<v>\d{2})\.(?P<collection>\d{3})\.(?P<prod_time>\d+)\.h5$",
    re.IGNORECASE,
)


def resolve_region_bounds(
    region: str | None = None,
    lat_min: int | float | None = None,
    lat_max: int | float | None = None,
    lon_min: int | float | None = None,
    lon_max: int | float | None = None,
) -> tuple[float, float, float, float]:
    """
    Resolve geographic bounds (lat_min, lat_max, lon_min, lon_max).
    Priority: explicit lat/lon overrides > named region preset > env defaults (East Asia).
    """
    if region:
        key = region.strip().lower()
        if key not in REGION_PRESETS:
            allowed = ", ".join(sorted(REGION_PRESETS))
            raise ValueError(f"Unknown region preset {region!r}. Allowed: {allowed}")
        base_lat_min, base_lat_max, base_lon_min, base_lon_max = REGION_PRESETS[key]
    else:
        base_lat_min, base_lat_max, base_lon_min, base_lon_max = get_vnp46a3_bounds()

    r_lat_min = float(base_lat_min if lat_min is None else lat_min)
    r_lat_max = float(base_lat_max if lat_max is None else lat_max)
    r_lon_min = float(base_lon_min if lon_min is None else lon_min)
    r_lon_max = float(base_lon_max if lon_max is None else lon_max)

    if not all(math.isfinite(v) for v in (r_lat_min, r_lat_max, r_lon_min, r_lon_max)):
        raise ValueError(
            f"Bounds must be finite numbers, got lat=[{r_lat_min}, {r_lat_max}], lon=[{r_lon_min}, {r_lon_max}]"
        )

    if r_lat_min < -90.0 or r_lat_max > 90.0 or r_lat_min >= r_lat_max:
        raise ValueError(
            f"Invalid latitude bounds: [{r_lat_min}, {r_lat_max}] (allowed: -90..90, lat_min < lat_max)"
        )
    if r_lon_min < -180.0 or r_lon_max > 180.0 or r_lon_min >= r_lon_max:
        raise ValueError(
            f"Invalid longitude bounds: [{r_lon_min}, {r_lon_max}] (allowed: -180..180, lon_min < lon_max)"
        )
    return (r_lat_min, r_lat_max, r_lon_min, r_lon_max)


def tile_to_bounds(tile_id: str) -> dict[str, int]:
    """Convert a Black Marble 10°x10° tile ID (e.g. 'h30v05') to geographic bounds."""
    match = re.fullmatch(r"h(\d{2})v(\d{2})", tile_id.strip().lower())
    if not match:
        raise ValueError(f"Invalid Black Marble tile ID: {tile_id!r}")
    h = int(match.group(1))
    v = int(match.group(2))
    if not (0 <= h <= 35 and 0 <= v <= 17):
        raise ValueError(f"Tile index out of global range (h00..h35, v00..v17): {tile_id!r}")
    west = h * 10 - 180
    east = west + 10
    north = 90 - v * 10
    south = north - 10
    return {"south": south, "north": north, "west": west, "east": east}


def bounds_to_tiles(
    lat_min: float,
    lat_max: float,
    lon_min: float,
    lon_max: float,
) -> list[str]:
    """
    Return all NASA Black Marble 10°x10° tile IDs ('hXXvYY') overlapping the
    open-interior bounding box [lat_min, lat_max] x [lon_min, lon_max].
    """
    if not all(math.isfinite(float(v)) for v in (lat_min, lat_max, lon_min, lon_max)):
        raise ValueError(
            f"Bounds must be finite numbers, got lat=[{lat_min}, {lat_max}], lon=[{lon_min}, {lon_max}]"
        )
    tiles: list[str] = []
    for h in range(36):
        tile_west = h * 10 - 180
        tile_east = tile_west + 10
        if tile_east <= lon_min or tile_west >= lon_max:
            continue
        for v in range(18):
            tile_north = 90 - v * 10
            tile_south = tile_north - 10
            if tile_north <= lat_min or tile_south >= lat_max:
                continue
            tiles.append(f"h{h:02d}v{v:02d}")
    return tiles


def parse_vnp46_filename(filename: str) -> dict[str, Any] | None:
    """Parse standard NASA VNP46 HDF5 filename into structured metadata."""
    base = filename.rsplit("/", 1)[-1].strip()
    match = _VNP46_FILENAME_RE.match(base)
    if not match:
        return None
    year = int(match.group("year"))
    doy = int(match.group("doy"))
    h = int(match.group("h"))
    v = int(match.group("v"))
    tile = f"h{h:02d}v{v:02d}"
    acq_date = (datetime(year, 1, 1) + timedelta(days=doy - 1)).strftime("%Y-%m-%d")
    return {
        "filename": base,
        "product": match.group("product").upper(),
        "year": year,
        "dayOfYear": doy,
        "acquisitionDate": acq_date,
        "tile": tile,
        "h": h,
        "v": v,
        "collection": match.group("collection"),
        "productionTime": match.group("prod_time"),
        "bounds": tile_to_bounds(tile),
    }


def _format_coord(val: float) -> str:
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Coordinate must be finite, got {val!r}")
    return str(int(fval)) if fval.is_integer() else f"{fval:g}"


def format_laads_bbox(
    lat_min: float,
    lat_max: float,
    lon_min: float,
    lon_max: float,
) -> str:
    """Format geographic bounds using LAADS API v2 spatial BBOX syntax."""
    return (
        f"[BBOX]W{_format_coord(lon_min)} "
        f"N{_format_coord(lat_max)} "
        f"E{_format_coord(lon_max)} "
        f"S{_format_coord(lat_min)}"
    )


def build_temporal_range(
    year: int | None = None,
    month: int | None = None,
    temporal_range: str | None = None,
) -> str:
    """
    Build a LAADS API v2 temporalRanges string ('YYYY-MM-DD..YYYY-MM-DD').
    If temporal_range is explicitly provided, it is returned as-is.
    """
    if temporal_range and temporal_range.strip():
        return temporal_range.strip()

    resolved_year = get_vnp46a3_default_year() if year is None else int(year)
    resolved_month = get_vnp46a3_default_month() if month is None else int(month)

    if resolved_month is not None:
        if not (1 <= resolved_month <= 12):
            raise ValueError(f"month must be between 1 and 12, got {resolved_month}")
        last_day = calendar.monthrange(resolved_year, resolved_month)[1]
        return f"{resolved_year:04d}-{resolved_month:02d}-01..{resolved_year:04d}-{resolved_month:02d}-{last_day:02d}"

    return f"{resolved_year:04d}-01-01..{resolved_year:04d}-12-31"


def build_details_url(
    *,
    product: str | None = None,
    temporal_range: str,
    lat_min: float,
    lat_max: float,
    lon_min: float,
    lon_max: float,
    archive_set: str | None = None,
    base_url: str | None = None,
) -> str:
    """Construct the LAADS API v2 /api/v2/content/details query URL."""
    api_base = (base_url or get_laads_api_base_url()).rstrip("/")
    resolved_product = (product or get_vnp46a3_product()).strip()
    resolved_archive = get_vnp46a3_archive_set() if archive_set is None else archive_set.strip()

    params: list[tuple[str, str]] = [
        ("products", resolved_product),
        ("temporalRanges", temporal_range),
        ("regions", format_laads_bbox(lat_min, lat_max, lon_min, lon_max)),
    ]
    if resolved_archive:
        params.append(("archiveSets", resolved_archive))

    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return f"{api_base}/api/v2/content/details?{query}"


def _build_laads_headers(token: str | None = None, accept: str | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": get_http_user_agent(),
        "X-Requested-With": "XMLHttpRequest",
    }
    if accept:
        headers["Accept"] = accept
    if token:
        cleaned = token.strip()
        if cleaned.lower().startswith("bearer "):
            cleaned = cleaned[7:].strip()
        if cleaned:
            headers["Authorization"] = f"Bearer {cleaned}"
    return headers


def _default_json_fetcher(url: str, headers: dict[str, str], timeout: int) -> dict[str, Any]:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = resp.read().decode("utf-8")
    return json.loads(payload)


def search_vnp46a3_files(
    *,
    year: int | None = None,
    month: int | None = None,
    temporal_range: str | None = None,
    region: str | None = None,
    lat_min: int | float | None = None,
    lat_max: int | float | None = None,
    lon_min: int | float | None = None,
    lon_max: int | float | None = None,
    product: str | None = None,
    archive_set: str | None = None,
    base_url: str | None = None,
    token: str | None = None,
    strict_tile_filter: bool = True,
    timeout: int = 60,
    max_pages: int = 50,
    json_fetcher: Callable[[str, dict[str, str], int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Discover VNP46A3 HDF5 granules via LAADS API v2 /api/v2/content/details.
    Filters discovered entries to .h5 files and (optionally) enforces exact 10°x10°
    tile overlap with the requested geographic bounds.
    """
    r_lat_min, r_lat_max, r_lon_min, r_lon_max = resolve_region_bounds(
        region=region,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
    )
    resolved_temporal = build_temporal_range(
        year=year,
        month=month,
        temporal_range=temporal_range,
    )
    api_base = (base_url or get_laads_api_base_url()).rstrip("/")
    resolved_product = (product or get_vnp46a3_product()).strip()
    resolved_archive = get_vnp46a3_archive_set() if archive_set is None else archive_set.strip()

    expected_tiles = bounds_to_tiles(r_lat_min, r_lat_max, r_lon_min, r_lon_max)
    expected_tile_set = set(expected_tiles)

    next_url: str | None = build_details_url(
        product=resolved_product,
        temporal_range=resolved_temporal,
        lat_min=r_lat_min,
        lat_max=r_lat_max,
        lon_min=r_lon_min,
        lon_max=r_lon_max,
        archive_set=resolved_archive,
        base_url=api_base,
    )
    query_url = next_url

    # Token is optional for /content/details metadata lookup, but included if configured.
    resolved_token = token
    if resolved_token is None:
        try:
            resolved_token = get_laads_api_token()
        except RuntimeError:
            resolved_token = None

    headers = _build_laads_headers(token=resolved_token, accept="application/json")
    fetcher = json_fetcher or _default_json_fetcher

    seen_names: set[str] = set()
    granules: list[dict[str, Any]] = []
    pages_fetched = 0

    while next_url and pages_fetched < max_pages:
        data = fetcher(next_url, headers, timeout)
        pages_fetched += 1

        raw_items = data.get("content", [])
        if not isinstance(raw_items, list):
            raw_items = []

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or not name.lower().endswith(".h5") or name in seen_names:
                continue

            parsed = parse_vnp46_filename(name)
            if strict_tile_filter and parsed and parsed["tile"] not in expected_tile_set:
                continue

            raw_link = str(item.get("downloadsLink") or "").strip()
            if raw_link:
                download_url = urllib.parse.urljoin(f"{api_base}/", raw_link)
            else:
                download_url = f"{api_base}/api/v2/content/archives/{urllib.parse.quote(name)}"

            raw_size = item.get("size")
            raw_cksum = item.get("cksum")
            if raw_cksum is None or raw_cksum == "":
                raw_cksum = item.get("checksum")
            checksum_val = str(raw_cksum).strip() if raw_cksum not in (None, "") else None

            granule: dict[str, Any] = {
                "name": name,
                "fileId": item.get("fileId"),
                "sizeBytes": int(raw_size) if raw_size not in (None, "") else None,
                "checksum": checksum_val,
                "archiveSets": item.get("archiveSets"),
                "downloadsLink": download_url,
            }
            if parsed:
                granule.update(
                    {
                        "product": parsed["product"],
                        "year": parsed["year"],
                        "dayOfYear": parsed["dayOfYear"],
                        "acquisitionDate": parsed["acquisitionDate"],
                        "tile": parsed["tile"],
                        "bounds": parsed["bounds"],
                    }
                )
            granules.append(granule)
            seen_names.add(name)

        next_link = data.get("nextPageLink")
        if next_link:
            next_url = urllib.parse.urljoin(f"{api_base}/", str(next_link))
        else:
            next_url = None

    granules.sort(key=lambda g: g["name"])

    return {
        "product": resolved_product,
        "archiveSet": resolved_archive or None,
        "temporalRange": resolved_temporal,
        "region": region.strip().lower() if region else None,
        "bounds": {
            "south": r_lat_min,
            "north": r_lat_max,
            "west": r_lon_min,
            "east": r_lon_max,
        },
        "targetTiles": expected_tiles,
        "queryUrl": query_url,
        "pagesFetched": pages_fetched,
        "totalGranules": len(granules),
        "granules": granules,
    }


def _build_posix_crc32_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        crc = i << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


_POSIX_CRC32_TABLE = _build_posix_crc32_table()


class _PosixCksum:
    """Streaming POSIX `cksum` (CRC-32, polynomial 0x04C11DB7, MSB-first + octet length)."""

    def __init__(self) -> None:
        self._crc = 0
        self._length = 0

    def update(self, data: bytes) -> None:
        crc = self._crc
        table = _POSIX_CRC32_TABLE
        for b in data:
            crc = ((crc << 8) ^ table[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
        self._crc = crc
        self._length += len(data)

    def hexdigest(self) -> str:
        crc = self._crc
        length = self._length
        table = _POSIX_CRC32_TABLE
        while length > 0:
            b = length & 0xFF
            crc = ((crc << 8) ^ table[((crc >> 24) ^ b) & 0xFF]) & 0xFFFFFFFF
            length >>= 8
        return str((~crc) & 0xFFFFFFFF)


class _Crc32Hasher:
    def __init__(self) -> None:
        self._crc = 0

    def update(self, data: bytes) -> None:
        self._crc = zlib.crc32(data, self._crc) & 0xFFFFFFFF

    def hexdigest(self) -> str:
        return f"{self._crc:08x}"


def _parse_checksum_spec(expected_checksum: str | int) -> tuple[str, str]:
    """
    Parse an expected checksum into (algorithm, normalized_expected_value).
    Supports LAADS POSIX `cksum` (decimal uint32), MD5, SHA-1, SHA-256, CRC32,
    and explicit `<algo>:<value>` prefixes.
    """
    raw = str(expected_checksum).strip()
    if not raw:
        raise ValueError("Expected checksum cannot be empty.")

    if ":" in raw:
        algo_raw, val_raw = raw.split(":", 1)
        algo = algo_raw.strip().lower().replace("-", "")
        val = val_raw.strip()
        if algo == "cksum":
            if not re.fullmatch(r"\d+", val) or int(val) > 0xFFFFFFFF:
                raise ValueError(f"Invalid POSIX cksum value: {expected_checksum!r}")
            return ("cksum", str(int(val)))
        if algo in ("md5", "sha1", "sha256", "crc32"):
            expected_len = {"md5": 32, "sha1": 40, "sha256": 64, "crc32": 8}[algo]
            val_hex = val.lower().removeprefix("0x")
            if not re.fullmatch(rf"[0-9a-f]{{{expected_len}}}", val_hex):
                raise ValueError(f"Invalid {algo} checksum value: {expected_checksum!r}")
            return (algo, val_hex)
        raise ValueError(f"Unsupported checksum algorithm {algo_raw!r} in {expected_checksum!r}")

    lower = raw.lower()
    if re.fullmatch(r"[0-9a-f]{64}", lower):
        return ("sha256", lower)
    if re.fullmatch(r"[0-9a-f]{40}", lower):
        return ("sha1", lower)
    if re.fullmatch(r"[0-9a-f]{32}", lower):
        return ("md5", lower)
    if re.fullmatch(r"\d+", raw) and int(raw) <= 0xFFFFFFFF:
        return ("cksum", str(int(raw)))
    if lower.startswith("0x") and re.fullmatch(r"0x[0-9a-f]{8}", lower):
        return ("crc32", lower[2:])
    if re.fullmatch(r"[0-9a-f]{8}", lower):
        return ("crc32", lower)

    raise ValueError(f"Unrecognized checksum format: {expected_checksum!r}")


def _new_checksum_hasher(algorithm: str) -> Any:
    if algorithm == "cksum":
        return _PosixCksum()
    if algorithm == "md5":
        return hashlib.md5()
    if algorithm == "sha1":
        return hashlib.sha1()
    if algorithm == "sha256":
        return hashlib.sha256()
    if algorithm == "crc32":
        return _Crc32Hasher()
    raise ValueError(f"Unsupported checksum algorithm: {algorithm!r}")


def _compute_file_posix_cksum(file_path: Path) -> str:
    """Compute POSIX cksum using native `cksum` binary (~200x faster on 100MB+ H5 files),
    falling back to pure-Python _PosixCksum if `cksum` is unavailable."""
    cksum_bin = shutil.which("cksum")
    if cksum_bin:
        proc = subprocess.run(
            [cksum_bin, str(file_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip().split()[0]

    ck = _PosixCksum()
    with file_path.open("rb") as fp:
        while True:
            chunk = fp.read(1024 * 1024)
            if not chunk:
                break
            ck.update(chunk)
    return ck.hexdigest()


def download_vnp46a3_file(
    download_url: str,
    dest_path: str | Path,
    *,
    token: str | None = None,
    timeout: int = 300,
    chunk_size: int = 1024 * 1024,
    verify_hdf5_signature: bool = True,
    expected_size: int | None = None,
    expected_checksum: str | int | None = None,
) -> dict[str, Any]:
    """
    Stream-download a single VNP46A3 HDF5 file from LAADS API v2 to disk using
    Bearer token authentication (never buffers the full HDF5 file in RAM).

    Verifies download integrity before moving the staging file into place:
      - non-empty payload
      - HTTP Content-Length match (when header is present and uncompressed)
      - expected_size match (when provided from LAADS /content/details metadata)
      - expected_checksum match (POSIX cksum, MD5, SHA-1, SHA-256, or CRC32)
      - HDF5 magic signature (when verify_hdf5_signature=True)
    """
    resolved_token = (token or "").strip() or get_laads_api_token()
    headers = _build_laads_headers(token=resolved_token)

    checksum_algo: str | None = None
    expected_digest: str | None = None
    hasher: Any = None
    use_native_cksum = False
    if expected_checksum is not None and str(expected_checksum).strip() != "":
        checksum_algo, expected_digest = _parse_checksum_spec(expected_checksum)
        if checksum_algo == "cksum" and shutil.which("cksum"):
            use_native_cksum = True
        else:
            hasher = _new_checksum_hasher(checksum_algo)

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix(dest.suffix + ".part")

    req = urllib.request.Request(download_url, headers=headers)
    total_bytes = 0
    header_buf = bytearray()
    content_length: int | None = None

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, tmp_dest.open("wb") as fp:
            raw_cl = resp.headers.get("Content-Length") if resp.headers else None
            content_encoding = (resp.headers.get("Content-Encoding") or "").strip().lower() if resp.headers else ""
            if raw_cl is not None and raw_cl.strip() != "" and content_encoding in ("", "identity"):
                try:
                    parsed_cl = int(raw_cl.strip())
                    if parsed_cl >= 0:
                        content_length = parsed_cl
                except ValueError:
                    content_length = None

            while True:
                chunk = resp.read(chunk_size)
                if not chunk:
                    break
                if len(header_buf) < len(HDF5_SIGNATURE):
                    needed = len(HDF5_SIGNATURE) - len(header_buf)
                    header_buf.extend(chunk[:needed])
                if hasher is not None:
                    hasher.update(chunk)
                fp.write(chunk)
                total_bytes += len(chunk)

        if total_bytes == 0:
            raise RuntimeError(f"Downloaded empty response from {download_url}")

        if content_length is not None and total_bytes != content_length:
            raise ValueError(
                f"Incomplete download from {download_url}: received {total_bytes} bytes, "
                f"expected Content-Length {content_length} bytes."
            )

        if expected_size is not None and total_bytes != int(expected_size):
            raise ValueError(
                f"Size mismatch for {download_url}: received {total_bytes} bytes, "
                f"expected {int(expected_size)} bytes from metadata."
            )

        if verify_hdf5_signature and not bytes(header_buf).startswith(HDF5_SIGNATURE):
            raise ValueError(
                f"Downloaded payload from {download_url} is not a valid HDF5 file "
                "(check NASA_EARTHDATA_TOKEN validity or Earthdata authorization)."
            )

        actual_digest: str | None = None
        if expected_digest is not None:
            if use_native_cksum:
                actual_digest = _compute_file_posix_cksum(tmp_dest)
            elif hasher is not None:
                actual_digest = hasher.hexdigest()
            if actual_digest != expected_digest:
                raise ValueError(
                    f"Checksum mismatch ({checksum_algo}) for {download_url}: "
                    f"actual={actual_digest}, expected={expected_digest}."
                )

        tmp_dest.replace(dest)
    except Exception:
        if tmp_dest.exists():
            try:
                tmp_dest.unlink()
            except OSError:
                pass
        raise

    return {
        "path": str(dest),
        "sizeBytes": total_bytes,
        "downloadUrl": download_url,
        "contentLength": content_length,
        "checksumAlgorithm": checksum_algo,
        "checksumVerified": expected_digest is not None,
    }
