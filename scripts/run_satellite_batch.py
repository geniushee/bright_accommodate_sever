#!/usr/bin/env python3
"""
CLI batch runner for KMA GEO-KOMPSAT-2A (GK2A) 10-minute satellite imagery collection
and East Asia 10°x10° Web Mercator tile generation (aligned with VIIRS VNP46A3 bounds).

Examples:
  # 1) Fetch latest 10-minute GK2A East Asia frame -> raw + public East Asia tiles
  python scripts/run_satellite_batch.py

  # 2) Fetch a specific 10-minute UTC slot (YYYYMMDDHHMM or ISO-8601)
  python scripts/run_satellite_batch.py --time 202612060000

  # 3) Backfill a 10-minute interval range
  python scripts/run_satellite_batch.py --start-time 2026-12-06T00:00:00Z --end-time 2026-12-06T01:00:00Z

  # 4) Re-tile an existing raw frame without re-downloading from KMA
  python scripts/run_satellite_batch.py --time 202612060000 --skip-download

  # 5) Dry-run (inspect target slot and tile configuration without uploading)
  python scripts/run_satellite_batch.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timezone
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

from satellite.batch import run_satellite_backfill, run_satellite_batch
from satellite.kma_client import KST
from settings import (
    get_gk2a_data_type,
    get_gk2a_default_area,
    get_gk2a_namespace,
    get_gk2a_tile_bounds,
    get_gk2a_tile_size,
    get_gk2a_tile_width,
)


def build_parser() -> argparse.ArgumentParser:
    d_lat_min, d_lat_max, d_lon_min, d_lon_max = get_gk2a_tile_bounds()
    parser = argparse.ArgumentParser(
        description=(
            "KMA GK2A 10-minute satellite batch: ingest raw image and publish "
            "VIIRS-aligned East Asia (lat 20..50, lon 100..150) 10°x10° Web Mercator tiles."
        )
    )
    parser.add_argument(
        "--time",
        dest="target_time",
        type=str,
        default=None,
        help="Target 10-minute slot (YYYYMMDDHHMM or ISO-8601; naive times default to KST +09:00). Omit for latest.",
    )
    parser.add_argument(
        "--start-time",
        type=str,
        default=None,
        help="Backfill range start time (YYYYMMDDHHMM or ISO-8601; naive times default to KST +09:00). Requires --end-time.",
    )
    parser.add_argument(
        "--end-time",
        type=str,
        default=None,
        help="Backfill range end time (YYYYMMDDHHMM or ISO-8601; naive times default to KST +09:00). Requires --start-time.",
    )
    parser.add_argument(
        "--tz",
        type=str,
        choices=["kst", "utc"],
        default="kst",
        help="Timezone for naive --time/--start-time/--end-time inputs (default: kst / Asia/Seoul +09:00)",
    )
    parser.add_argument(
        "--area",
        type=str,
        default=get_gk2a_default_area(),
        help="GK2A area code (default: ea for East Asia; supports ea, ko)",
    )
    parser.add_argument(
        "--data-type",
        type=str,
        default=get_gk2a_data_type(),
        help="GK2A channel/data type (default: ir105)",
    )
    parser.add_argument(
        "--namespace",
        type=str,
        default=get_gk2a_namespace(),
        help="Storage namespace prefix (default: cloud)",
    )
    parser.add_argument(
        "--lat-min",
        type=int,
        default=d_lat_min,
        help=f"Minimum tile latitude bound (default: {d_lat_min}, matching VIIRS East Asia)",
    )
    parser.add_argument(
        "--lat-max",
        type=int,
        default=d_lat_max,
        help=f"Maximum tile latitude bound (default: {d_lat_max}, matching VIIRS East Asia)",
    )
    parser.add_argument(
        "--lon-min",
        type=int,
        default=d_lon_min,
        help=f"Minimum tile longitude bound (default: {d_lon_min}, matching VIIRS East Asia)",
    )
    parser.add_argument(
        "--lon-max",
        type=int,
        default=d_lon_max,
        help=f"Maximum tile longitude bound (default: {d_lon_max}, matching VIIRS East Asia)",
    )
    parser.add_argument(
        "--tile-size",
        type=int,
        default=get_gk2a_tile_size(),
        help="Grid tile size in degrees (default: 10)",
    )
    parser.add_argument(
        "--tile-width",
        type=int,
        default=get_gk2a_tile_width(),
        help="Output PNG tile width in pixels (default: 512)",
    )
    parser.add_argument(
        "--threshold",
        type=int,
        default=145,
        help="IR105 grayscale cloud mask threshold 0..255 (default: 145)",
    )
    parser.add_argument(
        "--projection",
        type=str,
        default="auto",
        choices=["auto", "lcc_ea", "lcc_ko", "equirectangular"],
        help="Source image projection mode (default: auto)",
    )
    parser.add_argument(
        "--keep-empty-tiles",
        action="store_true",
        help="Upload completely transparent tiles instead of skipping them with hasData=false",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-download and overwrite raw image if already present in raw storage",
    )
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="Reuse existing raw image in raw storage and only regenerate service tiles",
    )
    fallback_group = parser.add_mutually_exclusive_group()
    fallback_group.add_argument(
        "--allow-fallback-slots",
        dest="allow_fallback_slots",
        action="store_true",
        default=None,
        help="Allow falling back to earlier 10-minute slots when the requested slot is unavailable",
    )
    fallback_group.add_argument(
        "--no-fallback-slots",
        dest="allow_fallback_slots",
        action="store_false",
        help="Require exact target 10-minute slot without falling back to earlier slots (default when --time is set)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print batch execution plan without downloading or uploading",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    default_tz = KST if args.tz == "kst" else timezone.utc

    common_kwargs = dict(
        default_tz=default_tz,
        area=args.area,
        data_type=args.data_type,
        sub_namespace=args.namespace,
        lat_min=args.lat_min,
        lat_max=args.lat_max,
        lon_min=args.lon_min,
        lon_max=args.lon_max,
        tile_size=args.tile_size,
        tile_width=args.tile_width,
        threshold=args.threshold,
        projection=args.projection,
        skip_empty=not args.keep_empty_tiles,
        overwrite=args.overwrite,
        skip_download=args.skip_download,
        dry_run=args.dry_run,
    )

    if args.start_time or args.end_time:
        if not (args.start_time and args.end_time):
            parser.error("Both --start-time and --end-time must be specified for backfill.")
        result = run_satellite_backfill(
            start_time=args.start_time,
            end_time=args.end_time,
            **common_kwargs,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("failedCount", 0) > 0:
            sys.exit(1)
        return

    result = run_satellite_batch(
        target_time=args.target_time,
        allow_fallback_slots=args.allow_fallback_slots,
        **common_kwargs,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
