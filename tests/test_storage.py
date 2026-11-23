"""
Unit tests for SatelliteStorage:
- Atomic file writes
- Manifest creation, sorting, deduplication
- Latest metadata monotonicity (pointer protection)
- Re-run idempotency
"""

import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime, timezone
import pytest
from PIL import Image

from packages.satellite.storage import (
    SatelliteStorage,
    format_utc_iso,
    parse_utc_iso,
)
from packages.satellite.processor import KO_BOUNDS


@pytest.fixture
def temp_storage():
    tmp_dir = tempfile.mkdtemp(prefix="starlight_test_")
    storage = SatelliteStorage(data_root=tmp_dir, url_prefix="/storage")
    yield storage
    shutil.rmtree(tmp_dir, ignore_errors=True)


def test_save_public_frame_and_manifest(temp_storage: SatelliteStorage):
    img = Image.new("RGBA", (100, 100), (255, 255, 255, 128))
    obs_time = datetime(2026, 11, 23, 13, 40, tzinfo=timezone.utc)

    res = temp_storage.save_public_frame(
        img=img,
        observed_at=obs_time,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
        is_mock=True,
    )

    expected_image_path = "/storage/test/satellite/frames/2026/11/23/1340.png"
    assert res["imagePath"] == expected_image_path
    assert res["observedAt"] == "2026-11-23T13:40:00Z"
    assert Path(res["filePath"]).exists()
    assert Path(res["manifestPath"]).exists()
    assert Path(res["latestMetaPath"]).exists()

    # Verify manifest content
    import json
    with open(res["manifestPath"], "r", encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["date"] == "2026-11-23"
    assert manifest["count"] == 1
    assert manifest["frames"][0]["observedAt"] == "2026-11-23T13:40:00Z"
    assert manifest["frames"][0]["imagePath"] == expected_image_path

    # Verify latest_meta.json
    with open(res["latestMetaPath"], "r", encoding="utf-8") as f:
        latest = json.load(f)
    assert latest["observedAt"] == "2026-11-23T13:40:00Z"
    assert latest["isMock"] is True
    assert latest["bounds"] == KO_BOUNDS


def test_idempotent_rerun_no_duplicate(temp_storage: SatelliteStorage):
    img = Image.new("RGBA", (100, 100), (255, 255, 255, 128))
    obs_time = datetime(2026, 11, 23, 13, 40, tzinfo=timezone.utc)

    # First run
    temp_storage.save_public_frame(
        img=img,
        observed_at=obs_time,
        sub_namespace="test/satellite",
        is_mock=True,
    )
    # Second run with same observation time
    res2 = temp_storage.save_public_frame(
        img=img,
        observed_at=obs_time,
        sub_namespace="test/satellite",
        is_mock=True,
    )

    import json
    with open(res2["manifestPath"], "r", encoding="utf-8") as f:
        manifest = json.load(f)

    # Must NOT have duplicate entries
    assert manifest["count"] == 1
    assert len(manifest["frames"]) == 1


def test_latest_pointer_protection_against_past_backfill(temp_storage: SatelliteStorage):
    img = Image.new("RGBA", (100, 100), (255, 255, 255, 128))
    time_newer = datetime(2026, 11, 23, 13, 50, tzinfo=timezone.utc)
    time_older = datetime(2026, 11, 23, 13, 40, tzinfo=timezone.utc)

    # 1. Save newer frame first
    res_newer = temp_storage.save_public_frame(
        img=img,
        observed_at=time_newer,
        sub_namespace="test/satellite",
        is_mock=True,
    )
    assert res_newer["isLatest"] is True

    # 2. Backfill older frame
    res_older = temp_storage.save_public_frame(
        img=img,
        observed_at=time_older,
        sub_namespace="test/satellite",
        is_mock=True,
    )
    assert res_older["isLatest"] is False

    # 3. Verify latest_meta.json still points to time_newer
    import json
    with open(res_older["latestMetaPath"], "r", encoding="utf-8") as f:
        latest = json.load(f)
    assert latest["observedAt"] == "2026-11-23T13:50:00Z"
    assert latest["imagePath"] == "/storage/test/satellite/frames/2026/11/23/1350.png"

    # 4. Manifest should contain both frames, ordered chronologically
    with open(res_older["manifestPath"], "r", encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["count"] == 2
    assert manifest["frames"][0]["observedAt"] == "2026-11-23T13:40:00Z"
    assert manifest["frames"][1]["observedAt"] == "2026-11-23T13:50:00Z"
