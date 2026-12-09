"""
Backfill / sync existing public object storage manifests into PostgreSQL (starlight DB).
Supports Light Pollution tiles_manifest.json, NASA VNP46A3 period manifests,
and GK2A satellite per-frame *_tiles_manifest.json files.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
PACKAGES_DIR = ROOT_DIR / "packages"
if str(PACKAGES_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGES_DIR))

from db import (
    session_scope,
    sync_light_pollution_manifest,
    sync_satellite_tiled_frame,
    sync_stays_list,
    sync_vnp46a3_manifest,
)
from settings import get_stays_object_key
from storage import S3StorageBackend, get_storage_backend


def _list_public_keys(store: Any, prefix: str) -> list[str]:
    if isinstance(store, S3StorageBackend):
        bucket = store._bucket_for("public")
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = store._client.list_objects_v2(**kwargs)
            for item in resp.get("Contents", []):
                keys.append(item["Key"])
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
        return sorted(keys)

    base = store.public_root / prefix
    if not base.exists():
        return []
    return sorted(str(p.relative_to(store.public_root)) for p in base.rglob("*") if p.is_file())


def sync_all_from_storage(*, lp_prefixes: list[str] | None = None) -> dict[str, Any]:
    store = get_storage_backend()
    summary: dict[str, Any] = {
        "backend": store.backend_name,
        "lightPollution": [],
        "vnp46a3": [],
        "satellite": {"frames": 0, "assets": 0},
        "stays": None,
    }

    with session_scope() as session:
        # 1. Light Pollution manifests
        for prefix in lp_prefixes or ["lightpollution", "tiles"]:
            manifest_key = f"{prefix.strip('/')}/tiles_manifest.json"
            manifest = store.get_json("public", manifest_key)
            if manifest and isinstance(manifest.get("tiles"), dict):
                res = sync_light_pollution_manifest(
                    session,
                    manifest,
                    tile_prefix=prefix.strip("/"),
                    activate=True,
                )
                summary["lightPollution"].append({"manifestKey": manifest_key, **res})

        # 2. NASA VNP46A3 monthly manifests
        vnp_keys = [
            k
            for k in _list_public_keys(store, "nasa/vnp46a3/")
            if k.endswith("/tiles_manifest.json")
        ]
        for idx, mkey in enumerate(vnp_keys):
            manifest = store.get_json("public", mkey)
            if not manifest:
                continue
            is_latest = idx == len(vnp_keys) - 1
            res = sync_vnp46a3_manifest(
                session,
                manifest,
                public_prefix="nasa/vnp46a3",
                activate=is_latest,
            )
            summary["vnp46a3"].append({"manifestKey": mkey, **res})

        # 3. GK2A Satellite per-frame tiled manifests
        sat_keys = [
            k
            for k in _list_public_keys(store, "cloud/")
            if k.endswith("_tiles_manifest.json")
        ]
        for mkey in sat_keys:
            frame_manifest = store.get_json("public", mkey)
            if not frame_manifest:
                continue
            res = sync_satellite_tiled_frame(
                session,
                frame_manifest,
                sub_namespace="cloud",
                namespace="production",
            )
            summary["satellite"]["frames"] += 1
            summary["satellite"]["assets"] += int(res.get("upsertedAssets", 0))

        # 4. Stays JSON if published
        stays_key = get_stays_object_key()
        stays_data = store.get_json("public", stays_key)
        if isinstance(stays_data, list) and stays_data:
            summary["stays"] = sync_stays_list(session, stays_data)

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync existing object storage manifests into starlight DB.")
    parser.add_argument(
        "--lp-prefix",
        action="append",
        dest="lp_prefixes",
        help="Light pollution public prefix(es) to check (default: lightpollution, tiles)",
    )
    args = parser.parse_args()
    result = sync_all_from_storage(lp_prefixes=args.lp_prefixes)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
