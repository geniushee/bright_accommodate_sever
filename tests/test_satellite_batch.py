"""
Unit and integration tests for the 10-minute GK2A satellite batch pipeline:
- KMA OpenAPI & direct repository client (10-min slot rounding, URL extraction, fallback)
- GK2A LCC projection and VIIRS-aligned East Asia (lat 20..50, lon 100..150) 10°x10° Web Mercator tiling
- End-to-end raw ingestion + tiled public publishing, idempotency, skip_download, and pointer monotonicity
- Airflow DAG schedule verification (`1-59/10 * * * *`, starting at 00:01 every 10 minutes)
"""

from __future__ import annotations

import io
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from packages.satellite.batch import (
    format_kst_iso,
    parse_slot_time,
    run_satellite_backfill,
    run_satellite_batch,
)
from packages.satellite.kma_client import (
    extract_candidate_urls,
    fetch_gk2a_image_data,
    round_down_10min,
    select_target_url,
)
from packages.satellite.processor import (
    EAST_ASIA_TILE_BOUNDS,
    clean_kma_color_overlays,
    latlon_to_gk2a_lcc_pixel,
    slice_satellite_to_mercator_tiles,
    strip_kma_header,
)
from packages.satellite.storage import SatelliteStorage
from packages.vnp46a3.client import REGION_PRESETS


def _make_synthetic_gk2a_png_bytes(width: int = 600, height: int = 520) -> bytes:
    """Create a synthetic grayscale IR105 PNG with bright clouds around the center (Korea/East Asia)."""
    arr = np.full((height, width), 40, dtype=np.uint8)
    # Bright cloud band across central East Asia (including Korea 30..40N, 120..130E)
    arr[int(height * 0.25) : int(height * 0.75), int(width * 0.30) : int(width * 0.75)] = 215
    buf = io.BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def temp_sat_storage():
    tmp_dir = tempfile.mkdtemp(prefix="starlight_gk2a_test_")
    storage = SatelliteStorage(data_root=tmp_dir, url_prefix="/storage")
    yield storage
    shutil.rmtree(tmp_dir, ignore_errors=True)


def test_round_down_10min():
    assert round_down_10min(datetime(2026, 12, 6, 0, 1, 25, tzinfo=timezone.utc)) == datetime(
        2026, 12, 6, 0, 0, 0, tzinfo=timezone.utc
    )
    assert round_down_10min(datetime(2026, 12, 6, 0, 11, 0, tzinfo=timezone.utc)) == datetime(
        2026, 12, 6, 0, 10, 0, tzinfo=timezone.utc
    )
    assert round_down_10min(datetime(2026, 12, 6, 23, 59, 59, tzinfo=timezone.utc)) == datetime(
        2026, 12, 6, 23, 50, 0, tzinfo=timezone.utc
    )


def test_extract_and_select_kma_urls():
    item = {
        "satImgC-file": (
            "[https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060000.srv.png, "
            "https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060000.png, "
            "https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060010.png]"
        )
    }
    urls = extract_candidate_urls(item)
    assert len(urls) == 3

    # Exact slot match prefers full-res .png over .srv.png
    target = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    selected_url, obs_dt = select_target_url(urls, target_time=target)
    assert selected_url.endswith("202612060000.png")
    assert obs_dt == target

    # Latest selection without target_time picks 00:10
    latest_url, latest_dt = select_target_url(urls, target_time=None)
    assert latest_url.endswith("202612060010.png")
    assert latest_dt == datetime(2026, 12, 6, 0, 10, tzinfo=timezone.utc)


def test_select_target_url_never_picks_future_slot():
    future_only = [
        "https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060010.png"
    ]
    target = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)

    # Even with allow_older_fallback=True, a future slot (00:10 > 00:00) must NOT be selected
    assert select_target_url(future_only, target_time=target, allow_older_fallback=True) == ("", None)
    assert select_target_url(future_only, target_time=target, allow_older_fallback=False) == ("", None)


def test_fetch_target_time_defaults_to_exact_slot_and_uses_sat_g2():
    png_bytes = _make_synthetic_gk2a_png_bytes()
    target = datetime(2026, 12, 6, 0, 10, tzinfo=timezone.utc)
    older_url = "https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060000.png"
    seen_urls: list[str] = []

    def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
        seen_urls.append(url)
        if "getInsightSatlit" in url:
            # Only older slot 00:00 exists; requested 00:10 does not exist
            return json.dumps(
                {"response": {"body": {"items": {"item": [{"satImgC-file": [older_url]}]}}}}
            ).encode("utf-8")
        if url == older_url:
            return png_bytes
        raise RuntimeError("404")

    # Default behavior for explicit target_time: strict exact match (must raise, NOT fall back to 00:00)
    with pytest.raises(RuntimeError):
        fetch_gk2a_image_data(
            service_key="test_api_key",
            area="ea",
            data_type="ir105",
            target_time=target,
            api_endpoint="https://example.test/kma/getInsightSatlit",
            repo_base_url="https://example.test/sat/gk2a",
            bytes_fetcher=fake_fetcher,
        )
    assert any("sat=G2" in u for u in seen_urls)

    # Explicit allow_fallback_slots=True still permits falling back to older slot 00:00
    data, obs_dt, src_url = fetch_gk2a_image_data(
        service_key="test_api_key",
        area="ea",
        data_type="ir105",
        target_time=target,
        allow_fallback_slots=True,
        api_endpoint="https://example.test/kma/getInsightSatlit",
        repo_base_url="https://example.test/sat/gk2a",
        bytes_fetcher=fake_fetcher,
    )
    assert data == png_bytes
    assert obs_dt == datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    assert src_url == older_url


def test_fetch_gk2a_image_data_openapi_and_fallback():
    png_bytes = _make_synthetic_gk2a_png_bytes()
    target = datetime(2026, 12, 6, 0, 10, tzinfo=timezone.utc)
    img_url = "https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060010.png"

    def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
        if "getInsightSatlit" in url:
            payload = {
                "response": {
                    "body": {
                        "items": {
                            "item": [{"satImgC-file": f"[{img_url}]"}],
                        }
                    }
                }
            }
            return json.dumps(payload).encode("utf-8")
        if url == img_url:
            return png_bytes
        raise RuntimeError("404")

    data, obs_dt, src_url = fetch_gk2a_image_data(
        service_key="test_api_key",
        area="ea",
        data_type="ir105",
        target_time=target,
        api_endpoint="https://example.test/kma/getInsightSatlit",
        repo_base_url="https://example.test/sat/gk2a",
        bytes_fetcher=fake_fetcher,
    )
    assert data == png_bytes
    assert obs_dt == target
    assert src_url == img_url


def test_strip_kma_header_and_clean_yellow_overlays():
    # 600x533 thumbnail has 13px dark top banner above 600x520 canonical EA map
    arr = np.full((533, 600, 3), 50, dtype=np.uint8)
    arr[:13, :, :] = 15  # dark title banner
    # Draw yellow coastline (RGB 255,255,0) over clear dark sky (value 50)
    arr[200, 100:200, :] = (255, 255, 0)
    img = Image.fromarray(arr, mode="RGB")

    cropped = strip_kma_header(img, profile_name="lcc_ea")
    assert cropped.size == (600, 520)

    cleaned = clean_kma_color_overlays(cropped)
    # Yellow line at y=200-13=187 should be inpainted back to ~50 (clear sky), NOT ~226 (fake cloud)
    assert float(cleaned[187, 150]) < 70.0


def test_lcc_center_and_east_asia_tile_grid_matches_viirs():
    # Origin (38N, 126E) maps to center (1500, 1300) on canonical 3000x2600 EA image
    cx, cy = latlon_to_gk2a_lcc_pixel(
        np.array([38.0]),
        np.array([126.0]),
        src_width=3000,
        src_height=2600,
        profile_name="lcc_ea",
    )
    assert abs(float(cx[0]) - 1500.0) < 1e-3
    assert abs(float(cy[0]) - 1300.0) < 1e-3

    # Verify EAST_ASIA_TILE_BOUNDS matches VIIRS VNP46A3 East Asia preset exactly
    v_lat_min, v_lat_max, v_lon_min, v_lon_max = REGION_PRESETS["east_asia"]
    assert (
        int(EAST_ASIA_TILE_BOUNDS["south"]),
        int(EAST_ASIA_TILE_BOUNDS["north"]),
        int(EAST_ASIA_TILE_BOUNDS["west"]),
        int(EAST_ASIA_TILE_BOUNDS["east"]),
    ) == (v_lat_min, v_lat_max, v_lon_min, v_lon_max)

    raw_img = Image.open(io.BytesIO(_make_synthetic_gk2a_png_bytes()))
    result = slice_satellite_to_mercator_tiles(
        raw_img,
        area="ea",
        lat_min=v_lat_min,
        lat_max=v_lat_max,
        lon_min=v_lon_min,
        lon_max=v_lon_max,
        tile_size=10,
        tile_width=128,
    )

    assert len(result["tiles"]) == 15  # 3 lat bands (20,30,40) x 5 lon bands (100..140)
    tile_map = {t["tileKey"]: t for t in result["tiles"]}
    assert "30_120" in tile_map
    assert tile_map["30_120"]["hasData"] is True
    assert tile_map["30_120"]["bounds"] == [30, 40, 120, 130]
    # Web Mercator height grows with latitude
    assert tile_map["40_120"]["height"] > tile_map["20_120"]["height"]


def test_run_satellite_batch_e2e_idempotency_and_pointer_protection(temp_sat_storage: SatelliteStorage):
    png_bytes = _make_synthetic_gk2a_png_bytes()
    slot_0010 = datetime(2026, 12, 6, 0, 10, tzinfo=timezone.utc)
    slot_0000 = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)

    def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
        if "getInsightSatlit" in url:
            payload = {
                "response": {
                    "body": {
                        "items": {
                            "item": [
                                {
                                    "satImgC-file": [
                                        "https://example.com/gk2a_ami_le1b_ir105_ea020lc_202612060000.png",
                                        "https://example.com/gk2a_ami_le1b_ir105_ea020lc_202612060010.png",
                                    ]
                                }
                            ]
                        }
                    }
                }
            }
            return json.dumps(payload).encode("utf-8")
        return png_bytes

    # 1. Run for 00:10 UTC
    res1 = run_satellite_batch(
        target_time=slot_0010,
        service_key="dummy_key",
        area="ea",
        data_type="ir105",
        sub_namespace="cloud",
        tile_width=128,
        storage=temp_sat_storage,
        bytes_fetcher=fake_fetcher,
    )
    assert res1["raw"]["status"] == "downloaded"
    assert res1["raw"]["rawKey"] == "cloud/20261206/0010.png"
    assert temp_sat_storage.raw_frame_exists(slot_0010, sub_namespace="cloud")
    assert res1["tiles"]["totalGridCells"] == 15
    assert res1["tiles"]["uploadedTiles"] >= 1
    assert res1["tiles"]["isLatest"] is True

    # 2. Re-run same slot (idempotent: raw skipped, no duplicate frame in manifest)
    res2 = run_satellite_batch(
        target_time=slot_0010,
        service_key="dummy_key",
        area="ea",
        data_type="ir105",
        sub_namespace="cloud",
        tile_width=128,
        storage=temp_sat_storage,
        bytes_fetcher=fake_fetcher,
    )
    assert res2["raw"]["status"] == "skipped_existing"

    # 3. Backfill older slot 00:00 -> latest_meta.json must NOT regress to 00:00
    res_older = run_satellite_batch(
        target_time=slot_0000,
        service_key="dummy_key",
        area="ea",
        data_type="ir105",
        sub_namespace="cloud",
        tile_width=128,
        storage=temp_sat_storage,
        bytes_fetcher=fake_fetcher,
    )
    assert res_older["tiles"]["isLatest"] is False

    latest_meta = temp_sat_storage.backend.get_json("public", "cloud/latest_meta.json")
    assert latest_meta is not None
    assert latest_meta["observedAt"] == "2026-12-06T00:10:00Z"
    assert latest_meta["tiled"] is True
    assert "30_120" in latest_meta["tiles"]

    day_manifest = temp_sat_storage.backend.get_json("public", "cloud/manifests/20261206.json")
    assert day_manifest is not None
    assert day_manifest["count"] == 2
    assert [f["observedAt"] for f in day_manifest["frames"]] == [
        "2026-12-06T00:00:00Z",
        "2026-12-06T00:10:00Z",
    ]

    # 4. skip_download reuses existing raw without calling fetcher
    res_retile = run_satellite_batch(
        target_time=slot_0010,
        skip_download=True,
        tile_width=64,
        storage=temp_sat_storage,
    )
    assert res_retile["raw"]["status"] == "reused_existing"
    assert res_retile["tiles"]["uploadedTiles"] >= 1


def test_parse_slot_time_defaults_to_kst_and_respects_explicit_tz():
    # Naive 12-digit and ISO strings default to KST (+09:00) -> converted to UTC internally
    assert parse_slot_time("202612060000") == datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert parse_slot_time("2026-12-06T00:00:00") == datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    assert parse_slot_time("2026-12-06T09:15:00+09:00") == datetime(2026, 12, 6, 0, 10, tzinfo=timezone.utc)
    # Explicit 'Z' stays UTC
    assert parse_slot_time("2026-12-06T00:00:00Z") == datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    assert format_kst_iso(datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)) == "2026-12-06T00:00:00+09:00"


def test_backfill_10min_range(temp_sat_storage: SatelliteStorage):
    png_bytes = _make_synthetic_gk2a_png_bytes()

    def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
        if "getInsightSatlit" in url:
            payload = {
                "response": {
                    "body": {
                        "items": {
                            "item": [
                                {
                                    "satImgC-file": [
                                        "https://example.com/gk2a_ami_le1b_ir105_ea020lc_202612060000.png",
                                        "https://example.com/gk2a_ami_le1b_ir105_ea020lc_202612060010.png",
                                        "https://example.com/gk2a_ami_le1b_ir105_ea020lc_202612060020.png",
                                    ]
                                }
                            ]
                        }
                    }
                }
            }
            return json.dumps(payload).encode("utf-8")
        return png_bytes

    # KST 09:00 ~ 09:20 == UTC 00:00 ~ 00:20
    summary = run_satellite_backfill(
        start_time="202612060900",
        end_time="202612060920",
        service_key="dummy_key",
        tile_width=64,
        storage=temp_sat_storage,
        bytes_fetcher=fake_fetcher,
    )
    assert summary["processed"] == 3
    assert summary["failedCount"] == 0
    assert summary["startKst"] == "2026-12-06T09:00:00+09:00"
    assert summary["endKst"] == "2026-12-06T09:20:00+09:00"


def test_airflow_dag_schedule_starts_at_0008_every_10_minutes():
    dag_path = Path(__file__).resolve().parent.parent / "airflow" / "dags" / "satellite_collector_dag.py"
    source = dag_path.read_text(encoding="utf-8")
    assert 'schedule_interval="8-59/10 * * * *"' in source
    assert '"retries": 4' in source
    assert '"retry_delay": timedelta(minutes=2)' in source
    assert 'conf.get("allow_fallback_slots", False)' in source
    assert "fetch_raw_op >> tile_publish_op" in source


def test_direct_repo_tries_srv_and_thn_suffixes_when_bare_png_returns_html():
    # Make a valid PNG > 10KB (min_bytes=10000 in direct repo check)
    arr = np.random.default_rng(42).integers(0, 255, size=(160, 160), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG")
    big_png = buf.getvalue()
    assert len(big_png) >= 10000

    target = datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc)
    seen_urls: list[str] = []

    def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> bytes:
        seen_urls.append(url)
        if url.endswith(".srv.png"):
            return big_png
        return b"<!DOCTYPE html><html>not found</html>"

    data, obs_dt, src_url = fetch_gk2a_image_data(
        service_key="",
        area="ea",
        data_type="ir105",
        target_time=target,
        repo_base_url="https://example.test/sat/gk2a",
        bytes_fetcher=fake_fetcher,
    )
    assert data == big_png
    assert obs_dt == target
    assert src_url.endswith("202612060700.srv.png")
    assert seen_urls == ["https://example.test/sat/gk2a/EA/gk2a_ami_le1b_ir105_ea020lc_202612060700.srv.png"]


def test_cli_backfill_exits_nonzero_on_failure(monkeypatch):
    import scripts.run_satellite_batch as cli

    monkeypatch.setattr(
        cli,
        "run_satellite_backfill",
        lambda **kwargs: {
            "start": "2026-12-06T00:00:00Z",
            "end": "2026-12-06T01:00:00Z",
            "processed": 0,
            "failedCount": 7,
            "failed": [{"slot": "2026-12-06T00:00:00Z", "error": "not found"}],
            "results": [],
        },
    )
    monkeypatch.setattr(
        "sys.argv",
        ["run_satellite_batch.py", "--start-time", "202612060000", "--end-time", "202612060100"],
    )
    with pytest.raises(SystemExit) as exc_info:
        cli.main()
    assert exc_info.value.code == 1
