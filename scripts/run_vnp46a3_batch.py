#!/usr/bin/env python3
"""
Manual CLI batch runner for NASA Black Marble VNP46A3 (Monthly Nighttime Lights)
via NASA LAADS DAAC API v2.

Reference:
  https://ladsweb.modaps.eosdis.nasa.gov/tools-and-services/api-v2/quick-start-guide/

Examples:
  # 1) Default region (East Asia: lat 20..50, lon 100..150) for January 2025
  python scripts/run_vnp46a3_batch.py --year 2025 --month 1

  # 2) Dry-run discovery only (inspect target tiles and matching VNP46A3 files without downloading)
  python scripts/run_vnp46a3_batch.py --year 2025 --month 1 --dry-run

  # 3) Named region preset (korea -> h30v05, lat 30..40, lon 120..130)
  python scripts/run_vnp46a3_batch.py --year 2025 --month 1 --region korea

  # 4) Custom geographic bounds (same style as run_light_pollution_batch.py)
  python scripts/run_vnp46a3_batch.py --year 2025 --month 1 \
    --lat-min 30 --lat-max 40 --lon-min 120 --lon-max 130
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))


def _load_dotenv_if_present(env_path: Path) -> None:
    """Load key=value pairs from .env into os.environ without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


_load_dotenv_if_present(ROOT / ".env")

from settings import (
    get_vnp46a3_archive_set,
    get_vnp46a3_bounds,
    get_vnp46a3_default_month,
    get_vnp46a3_default_year,
    get_vnp46a3_product,
    get_vnp46a3_raw_prefix,
)
from vnp46a3.batch import run_vnp46a3_batch
from vnp46a3.client import REGION_PRESETS


def build_parser() -> argparse.ArgumentParser:
    d_lat_min, d_lat_max, d_lon_min, d_lon_max = get_vnp46a3_bounds()
    parser = argparse.ArgumentParser(
        description=(
            "Manual batch: discover and download NASA VNP46A3 HDF5 granules by region "
            "using LAADS DAAC API v2 (default region: East Asia)."
        )
    )
    parser.add_argument(
        "--year",
        type=int,
        default=get_vnp46a3_default_year(),
        help="Target dataset year (env: VNP46A3_DEFAULT_YEAR)",
    )
    parser.add_argument(
        "--month",
        type=int,
        default=get_vnp46a3_default_month(),
        help="Target month 1..12; omit to query full year (env: VNP46A3_DEFAULT_MONTH)",
    )
    parser.add_argument(
        "--temporal-range",
        type=str,
        default=None,
        help="Explicit LAADS temporalRanges value (e.g. '2025-01-01..2025-03-31'), overrides --year/--month",
    )
    parser.add_argument(
        "--region",
        type=str,
        choices=sorted(REGION_PRESETS.keys()),
        default=None,
        help="Named region preset (default when omitted: env bounds -> East Asia 20..50, 100..150)",
    )
    parser.add_argument(
        "--lat-min",
        type=float,
        default=None,
        help=f"Minimum latitude bound override (env VNP46A3_LAT_MIN default: {d_lat_min})",
    )
    parser.add_argument(
        "--lat-max",
        type=float,
        default=None,
        help=f"Maximum latitude bound override (env VNP46A3_LAT_MAX default: {d_lat_max})",
    )
    parser.add_argument(
        "--lon-min",
        type=float,
        default=None,
        help=f"Minimum longitude bound override (env VNP46A3_LON_MIN default: {d_lon_min})",
    )
    parser.add_argument(
        "--lon-max",
        type=float,
        default=None,
        help=f"Maximum longitude bound override (env VNP46A3_LON_MAX default: {d_lon_max})",
    )
    parser.add_argument(
        "--product",
        type=str,
        default=get_vnp46a3_product(),
        help="LAADS product short name (env: VNP46A3_PRODUCT, default: VNP46A3)",
    )
    parser.add_argument(
        "--archive-set",
        type=str,
        default=get_vnp46a3_archive_set(),
        help="LAADS archiveSet / collection ID (env: VNP46A3_ARCHIVE_SET, default: 5200; pass '' to omit)",
    )
    parser.add_argument(
        "--raw-prefix",
        type=str,
        default=get_vnp46a3_raw_prefix(),
        help="Raw storage object key prefix (env: VNP46A3_RAW_PREFIX, default: viirs)",
    )
    parser.add_argument(
        "--render-tiles",
        action="store_true",
        help="Also render downloaded VNP46A3 H5 granules into Web Mercator RGBA VIIRS PNG tiles in public storage",
    )
    parser.add_argument(
        "--public-prefix",
        type=str,
        default="nasa/vnp46a3",
        help="Public storage prefix for rendered VIIRS PNG tiles and manifests (default: nasa/vnp46a3)",
    )
    parser.add_argument(
        "--no-publish-latest",
        action="store_true",
        help="Do not update {public_prefix}/latest_manifest.json when rendering tiles",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download and overwrite files that already exist in raw storage",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Discover matching granules via LAADS API v2 without downloading or uploading",
    )
    parser.add_argument(
        "--no-strict-tile-filter",
        action="store_true",
        help="Keep all granules returned by LAADS BBOX search without strict 10-deg tile filtering",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    result = run_vnp46a3_batch(
        year=args.year,
        month=args.month,
        temporal_range=args.temporal_range,
        region=args.region,
        lat_min=args.lat_min,
        lat_max=args.lat_max,
        lon_min=args.lon_min,
        lon_max=args.lon_max,
        product=args.product,
        archive_set=args.archive_set,
        raw_prefix=args.raw_prefix,
        public_prefix=args.public_prefix,
        render_tiles=args.render_tiles,
        publish_latest=not args.no_publish_latest,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
        strict_tile_filter=not args.no_strict_tile_filter,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
