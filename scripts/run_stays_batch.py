"""
CLI runner for initial & periodic TourAPI accommodation collection,
light-pollution raster Bortle evaluation, and PostgreSQL / Object Storage sync.

Usage:
    python scripts/run_stays_batch.py --year 2025
    python scripts/run_stays_batch.py --year 2025 --max-bortle 9 --limit 0
    python scripts/run_stays_batch.py --year 2025 --area-codes 32,35,33
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
PACKAGES_DIR = ROOT_DIR / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from settings import get_lp_default_year, get_stays_max_bortle, get_stays_target_limit
from stays.collector import collect_and_publish_stays
from storage import get_storage_backend


def _load_dotenv_if_present() -> None:
    env_path = ROOT_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        key = k.strip()
        if key and key not in os.environ:
            os.environ[key] = v.strip().strip('"').strip("'")


def main() -> None:
    _load_dotenv_if_present()

    parser = argparse.ArgumentParser(
        description="Collect nationwide TourAPI stays, evaluate Bortle via light pollution raster, and sync to DB/storage."
    )
    parser.add_argument("--year", type=int, default=get_lp_default_year(), help="Light pollution raster year (default: 2025)")
    parser.add_argument(
        "--max-bortle",
        type=int,
        default=get_stays_max_bortle(),
        help="Max Bortle scale to store (1..9, default from STAYS_MAX_BORTLE or 9)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=get_stays_target_limit(),
        help="Max stays to store (0 = unlimited/all, default from STAYS_TARGET_LIMIT or 0)",
    )
    parser.add_argument(
        "--area-codes",
        type=str,
        default="",
        help="Optional comma-separated TourAPI areaCode list (empty = all 17 nationwide areas)",
    )
    parser.add_argument("--raw-key", type=str, default=None, help="Optional raw storage key for light pollution PNG")
    args = parser.parse_args()

    service_key = os.getenv("TOUR_API_KEY", "").strip()
    area_codes = [int(x.strip()) for x in args.area_codes.split(",") if x.strip().isdigit()] if args.area_codes else None

    backend = get_storage_backend()
    result = collect_and_publish_stays(
        service_key=service_key,
        target_limit=args.limit,
        year=args.year,
        raw_key=args.raw_key,
        backend=backend,
        max_bortle=args.max_bortle,
        area_codes=area_codes,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
