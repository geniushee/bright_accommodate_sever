#!/usr/bin/env python3
"""
Manual CLI batch runner for World Light Pollution Atlas.
Downloads borderless full-resolution world map (1/120 deg, 43200x16800) from
https://djlorenz.github.io/astronomy/lp/, stores it in raw storage, generates
10°x10° Web Mercator RGBA tiles, and uploads tiles + manifest to public storage.

Examples:
  # Full world download + tile generation + upload (MinIO / R2 via env vars)
  python scripts/run_light_pollution_batch.py --year 2025

  # Re-run tile generation only from already uploaded raw object
  python scripts/run_light_pollution_batch.py --year 2025 --skip-download

  # Quick regional smoke test (Korea 30..40, 120..130) with isolated prefix to avoid overwriting global tiles_manifest.json
  python scripts/run_light_pollution_batch.py --year 2025 --lat-min 30 --lat-max 40 --lon-min 120 --lon-max 130 --tile-prefix smoke-korea
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))

from light_pollution.batch import run_world_light_pollution_batch
from settings import (
    get_lp_bounds,
    get_lp_default_year,
    get_lp_tile_prefix,
    get_lp_tile_size,
)


def build_parser() -> argparse.ArgumentParser:
    default_lat_min, default_lat_max, default_lon_min, default_lon_max = get_lp_bounds()
    parser = argparse.ArgumentParser(
        description="Manual batch: download borderless world light pollution PNG, split 10-deg tiles, and upload to object storage."
    )
    parser.add_argument("--year", type=int, default=get_lp_default_year(), help="Atlas dataset year (env: LP_DEFAULT_YEAR)")
    parser.add_argument(
        "--index-url",
        type=str,
        default=None,
        help="Atlas index URL to crawl (default: LP_ATLAS_INDEX_URL env var)",
    )
    parser.add_argument(
        "--source-url",
        type=str,
        default=None,
        help="Explicit direct download URL for borderless world PNG/ZIP (overrides crawling)",
    )
    parser.add_argument(
        "--local-file",
        type=str,
        default=None,
        help="Upload and process a local borderless world PNG instead of downloading over HTTP",
    )
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="Skip download/upload of raw PNG and reuse raw/lightpollution/world{year}.png",
    )
    parser.add_argument(
        "--allow-non-fullres",
        action="store_true",
        help="Allow PNG dimensions other than 43200x16800 (for testing)",
    )
    parser.add_argument("--tile-size", type=int, default=get_lp_tile_size(), help="Tile grid size in degrees (env: LP_TILE_SIZE)")
    parser.add_argument("--lat-min", type=int, default=default_lat_min, help="Minimum latitude bound (env: LP_LAT_MIN)")
    parser.add_argument("--lat-max", type=int, default=default_lat_max, help="Maximum latitude bound (env: LP_LAT_MAX)")
    parser.add_argument("--lon-min", type=int, default=default_lon_min, help="Minimum longitude bound (env: LP_LON_MIN)")
    parser.add_argument("--lon-max", type=int, default=default_lon_max, help="Maximum longitude bound (env: LP_LON_MAX)")
    parser.add_argument(
        "--tile-prefix",
        type=str,
        default=get_lp_tile_prefix(),
        help="Public storage key prefix for generated tiles (env: LP_TILE_PREFIX)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    is_partial_region = (
        args.lat_min != -65
        or args.lat_max != 75
        or args.lon_min != -180
        or args.lon_max != 180
    )
    if is_partial_region and args.tile_prefix.strip("/") == "lightpollution":
        print(
            "[WARN] 부분 영역 실행에 기본 --tile-prefix lightpollution 을 사용하면 전 세계 tiles_manifest.json 을 덮어씁니다. "
            "지역 테스트 시 --tile-prefix smoke-korea 등 별도 경로 지정을 권장합니다.",
            file=sys.stderr,
        )

    result = run_world_light_pollution_batch(
        year=args.year,
        index_url=args.index_url,
        source_url=args.source_url,
        local_file=args.local_file,
        skip_download=args.skip_download,
        require_full_res=not args.allow_non_fullres,
        tile_size=args.tile_size,
        lat_min=args.lat_min,
        lat_max=args.lat_max,
        lon_min=args.lon_min,
        lon_max=args.lon_max,
        tile_prefix=args.tile_prefix,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
