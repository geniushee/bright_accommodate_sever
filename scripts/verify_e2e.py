#!/usr/bin/env python3
"""
Comprehensive End-to-End Verification Script
Tests:
1. Test pipeline generation of frames and JSON
2. FastAPI HTTP 200 static and API responses
3. Idempotency upon re-running identical observation slot
4. Monotonic pointer protection upon backfilling older observation slot
5. Manifest chronological ordering and deduplication
6. DAG file parsing and syntax integrity
"""

import sys
import json
from pathlib import Path
from datetime import datetime, timezone
from fastapi.testclient import TestClient

# Setup python path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "packages"))

from satellite.storage import SatelliteStorage, parse_utc_iso
from satellite.collector import generate_mock_frame, publish_frame
from satellite.processor import KO_BOUNDS
from app.main import app

def run_verification():
    print("=" * 70)
    print("  STARLIGHT STAY - SATELLITE SERVING E2E VERIFICATION")
    print("=" * 70)

    data_root = ROOT / "local_storage"
    storage = SatelliteStorage(data_root=data_root, url_prefix="/storage")
    client = TestClient(app)

    # ---------------------------------------------------------
    # 1. Run First Test Slot (2026-11-23T13:40:00Z)
    # ---------------------------------------------------------
    t1 = parse_utc_iso("2026-11-23T13:40:00Z")
    print(f"\n[Step 1] Publishing test frame for slot T1: {t1.isoformat()}...")
    img1, _ = generate_mock_frame(observed_at=t1, area="ko")
    res1 = publish_frame(
        storage=storage,
        img=img1,
        observed_at=t1,
        is_mock=True,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
    )
    print(f"  Result: {res1}")
    assert Path(res1["filePath"]).exists(), "PNG frame not found on disk"
    assert Path(res1["manifestPath"]).exists(), "Manifest JSON not found on disk"
    assert Path(res1["latestMetaPath"]).exists(), "Latest meta JSON not found on disk"

    # ---------------------------------------------------------
    # 2. FastAPI HTTP 200 Validation
    # ---------------------------------------------------------
    print("\n[Step 2] Verifying FastAPI HTTP 200 responses...")
    # Health check
    r_health = client.get("/health")
    assert r_health.status_code == 200, f"Health check failed: {r_health.status_code}"
    print("  ✓ GET /health -> 200 OK")

    # Latest meta via StaticFiles
    r_meta_static = client.get("/storage/test/satellite/latest_meta.json")
    assert r_meta_static.status_code == 200, f"Static meta failed: {r_meta_static.status_code}"
    meta_json = r_meta_static.json()
    assert meta_json["observedAt"] == "2026-11-23T13:40:00Z"
    assert meta_json["imagePath"] == "/storage/test/satellite/frames/2026/11/23/1340.png"
    assert meta_json["isMock"] is True
    print(f"  ✓ GET /storage/test/satellite/latest_meta.json -> 200 OK (observedAt: {meta_json['observedAt']})")

    # Frame PNG via StaticFiles
    r_img = client.get(meta_json["imagePath"])
    assert r_img.status_code == 200, f"Static PNG failed: {r_img.status_code}"
    assert r_img.content[:8] == b"\x89PNG\r\n\x1a\n", "Invalid PNG header"
    print(f"  ✓ GET {meta_json['imagePath']} -> 200 OK ({len(r_img.content)} bytes, valid PNG header)")

    # Day manifest via StaticFiles
    r_manifest = client.get("/storage/test/satellite/manifests/2026/11/23.json")
    assert r_manifest.status_code == 200, f"Manifest failed: {r_manifest.status_code}"
    manifest_json = r_manifest.json()
    assert manifest_json["count"] == 1
    print(f"  ✓ GET /storage/test/satellite/manifests/2026/11/23.json -> 200 OK (count: {manifest_json['count']})")

    # ---------------------------------------------------------
    # 3. Idempotency Check (Re-running Same Time T1)
    # ---------------------------------------------------------
    print(f"\n[Step 3] Re-running identical slot T1 to verify idempotency...")
    img1_dup, _ = generate_mock_frame(observed_at=t1, area="ko")
    publish_frame(
        storage=storage,
        img=img1_dup,
        observed_at=t1,
        is_mock=True,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
    )
    with open(res1["manifestPath"], "r", encoding="utf-8") as f:
        manifest_after_dup = json.load(f)
    assert manifest_after_dup["count"] == 1, f"Duplicate found! Count: {manifest_after_dup['count']}"
    assert len(manifest_after_dup["frames"]) == 1, "Duplicate frame in list"
    print("  ✓ Idempotency verified: re-running slot 1340 did NOT duplicate frame in manifest (count=1)")

    # ---------------------------------------------------------
    # 4. Advancement to Newer Slot T2 (2026-11-23T13:50:00Z)
    # ---------------------------------------------------------
    t2 = parse_utc_iso("2026-11-23T13:50:00Z")
    print(f"\n[Step 4] Publishing newer slot T2: {t2.isoformat()}...")
    img2, _ = generate_mock_frame(observed_at=t2, area="ko")
    res2 = publish_frame(
        storage=storage,
        img=img2,
        observed_at=t2,
        is_mock=True,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
    )
    assert res2["isLatest"] is True
    with open(res2["latestMetaPath"], "r", encoding="utf-8") as f:
        latest_after_t2 = json.load(f)
    assert latest_after_t2["observedAt"] == "2026-11-23T13:50:00Z"
    assert latest_after_t2["imagePath"] == "/storage/test/satellite/frames/2026/11/23/1350.png"
    print(f"  ✓ Latest pointer advanced to T2: {latest_after_t2['imagePath']}")

    # ---------------------------------------------------------
    # 5. Backfill Older Slot T0 (2026-11-23T13:30:00Z)
    # ---------------------------------------------------------
    t0 = parse_utc_iso("2026-11-23T13:30:00Z")
    print(f"\n[Step 5] Backfilling past slot T0: {t0.isoformat()}...")
    img0, _ = generate_mock_frame(observed_at=t0, area="ko")
    res0 = publish_frame(
        storage=storage,
        img=img0,
        observed_at=t0,
        is_mock=True,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
    )
    assert res0["isLatest"] is False, "Backfilled frame should NOT be marked latest"
    with open(res0["latestMetaPath"], "r", encoding="utf-8") as f:
        latest_after_t0 = json.load(f)
    # Latest pointer MUST NOT regress to 13:30!
    assert latest_after_t0["observedAt"] == "2026-11-23T13:50:00Z", f"Pointer regressed to {latest_after_t0['observedAt']}"
    print(f"  ✓ Monotonicity preserved: latest_meta still points to {latest_after_t0['observedAt']} (not regressed)")

    # Check manifest ordering
    with open(res0["manifestPath"], "r", encoding="utf-8") as f:
        final_manifest = json.load(f)
    assert final_manifest["count"] == 3
    times = [item["observedAt"] for item in final_manifest["frames"]]
    assert times == ["2026-11-23T13:30:00Z", "2026-11-23T13:40:00Z", "2026-11-23T13:50:00Z"], f"Bad ordering: {times}"
    print(f"  ✓ Manifest sorted chronologically: {times}")

    # ---------------------------------------------------------
    # 6. DAG Syntax & Static Analysis Check
    # ---------------------------------------------------------
    print("\n[Step 6] Validating Airflow DAG syntax and imports...")
    import py_compile
    dags_dir = ROOT / "airflow" / "dags"
    for dag_file in dags_dir.glob("*.py"):
        py_compile.compile(str(dag_file), doraise=True)
        print(f"  ✓ Syntax check passed: {dag_file.name}")

    print("\n" + "=" * 70)
    print("  ALL E2E VERIFICATIONS PASSED SUCCESSFULLY! (100% OK)")
    print("=" * 70)

if __name__ == "__main__":
    run_verification()
