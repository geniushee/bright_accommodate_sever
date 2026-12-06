#!/usr/bin/env python3
"""
CLI utility to run the test satellite pipeline directly without Airflow.
Useful for local verification, debugging, or CI tests.
"""

import os
import sys
import argparse
from datetime import datetime, timezone
from pathlib import Path

# Add project root to python path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "packages"))

from satellite.storage import SatelliteStorage, format_utc_iso, parse_utc_iso
from satellite.collector import generate_mock_frame, publish_frame
from satellite.processor import KO_BOUNDS


def main():
    parser = argparse.ArgumentParser(description="Run test satellite pipeline locally")
    parser.add_argument(
        "--time",
        type=str,
        default=None,
        help="UTC ISO time string (e.g. 2026-11-23T13:40:00Z). Defaults to current UTC 10-min slot.",
    )
    parser.add_argument(
        "--data-root",
        type=str,
        default=str(Path(__file__).resolve().parent.parent / "local_storage"),
        help="Root storage directory (contains raw, public, and private)",
    )
    parser.add_argument(
        "--namespace",
        type=str,
        default="test/cloud",
        help="Sub-namespace (default: test/cloud)",
    )
    args = parser.parse_args()

    if args.time:
        obs_time = parse_utc_iso(args.time)
    else:
        now = datetime.now(timezone.utc)
        base_minute = (now.minute // 10) * 10
        obs_time = now.replace(minute=base_minute, second=0, microsecond=0)

    print(f"🚀 Running test pipeline for observation time: {format_utc_iso(obs_time)}")
    print(f"📁 Storage root: {args.data_root}")

    img, _ = generate_mock_frame(observed_at=obs_time, area="ko")
    storage = SatelliteStorage(data_root=args.data_root, url_prefix="/storage")

    result = publish_frame(
        storage=storage,
        img=img,
        observed_at=obs_time,
        is_mock=True,
        sub_namespace=args.namespace,
        bounds=KO_BOUNDS,
    )

    print("\n✅ Successfully published test frame!")
    print(f"  - Observed At:    {result['observedAt']}")
    print(f"  - Image URL Path: {result['imagePath']}")
    print(f"  - Local File:     {result['filePath']}")
    print(f"  - Manifest:       {result['manifestPath']}")
    print(f"  - Latest Meta:    {result['latestMetaPath']}")
    print(f"  - Is Latest:      {result['isLatest']}")


if __name__ == "__main__":
    main()
