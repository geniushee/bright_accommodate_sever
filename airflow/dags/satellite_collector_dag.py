"""
Airflow DAG: GK2A Satellite Collector & East Asia Tiling DAG (satellite_collector_dag)
- Schedule: every 10 minutes starting at 00:08 (`8-59/10 * * * *` -> 00:08, 00:18, 00:28, ..., 23:58)
  to accommodate KMA GK2A ~4-6 minute publication latency after each 10-minute observation slot.
- Phase 1 (fetch_raw_frame):
    Fetches the 10-minute KMA GEO-KOMPSAT-2A (GK2A) satellite image (default: East Asia `ea`, `ir105`)
    using `KMA_SERVICE_KEY` from `.env` (with KMA repository fallback) and stores the unmodified
    original in raw object storage (`raw/cloud/YYYYMMDD/HHMM.png`).
- Phase 2 (tile_and_publish_frame):
    Reads the raw image, reprojects and slices it into 10°x10° Web Mercator RGBA cloud tiles
    matching the VIIRS VNP46A3 East Asia grid (`lat 20..50, lon 100..150`), and publishes
    the tiles, per-frame tile manifest, day manifest, and `latest_meta.json` to public storage.
- On acquisition failure: raises exception cleanly (never substitutes mock images into production).

Optional manual trigger config JSON (`dag_run.conf`):
{
  "target_time": "2026-12-06T00:00:00Z",
  "area": "ea",
  "data_type": "ir105",
  "sub_namespace": "cloud",
  "lat_min": 20,
  "lat_max": 50,
  "lon_min": 100,
  "lon_max": 150,
  "tile_size": 10,
  "tile_width": 512,
  "threshold": 145,
  "overwrite": false,
  "skip_download": false,
  "allow_fallback_slots": false
}
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    import pendulum

    _KST_START_DATE = pendulum.datetime(2026, 1, 1, tz="Asia/Seoul")
except ImportError:
    _KST_START_DATE = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=9)))

try:
    from satellite.batch import (
        fetch_gk2a_raw_frame,
        format_kst_iso,
        parse_slot_time,
        tile_and_publish_gk2a_frame,
    )
    from satellite.kma_client import round_down_10min
    from satellite.storage import SatelliteStorage, format_utc_iso
    from settings import (
        get_gk2a_data_type,
        get_gk2a_default_area,
        get_gk2a_namespace,
        get_gk2a_tile_bounds,
        get_gk2a_tile_size,
        get_gk2a_tile_width,
        get_kma_service_key,
    )
except ImportError:
    import sys

    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(
        0,
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")),
    )
    from satellite.batch import (
        fetch_gk2a_raw_frame,
        format_kst_iso,
        parse_slot_time,
        tile_and_publish_gk2a_frame,
    )
    from satellite.kma_client import round_down_10min
    from satellite.storage import SatelliteStorage, format_utc_iso
    from settings import (
        get_gk2a_data_type,
        get_gk2a_default_area,
        get_gk2a_namespace,
        get_gk2a_tile_bounds,
        get_gk2a_tile_size,
        get_gk2a_tile_width,
        get_kma_service_key,
    )


def _get_conf(context: dict) -> dict:
    dag_run = context.get("dag_run")
    return (dag_run.conf or {}) if dag_run else {}


def _opt_int(conf: dict, key: str, default: int) -> int:
    val = conf.get(key)
    return default if val is None or val == "" else int(val)


def _resolve_target_slot(context: dict) -> datetime:
    """
    Resolve the 10-minute UTC observation slot:
      1) Explicit `dag_run.conf["target_time"]` if provided.
      2) `data_interval_end` for scheduled runs (e.g., 00:01 run -> 00:00 UTC slot).
      3) Fallback to `logical_date` or current UTC rounded down to 10-minute slot.
    """
    conf = _get_conf(context)
    if conf.get("target_time"):
        parsed = parse_slot_time(conf["target_time"])
        if parsed is not None:
            return parsed

    dag_run = context.get("dag_run")
    run_type = getattr(dag_run, "run_type", None) if dag_run else None
    if str(run_type) == "scheduled" and context.get("data_interval_end"):
        return round_down_10min(context["data_interval_end"])

    base_dt = context.get("data_interval_end") or context.get("logical_date") or datetime.now(timezone.utc)
    return round_down_10min(base_dt)


def fetch_raw_frame_task(**context) -> dict:
    """
    Phase 1: Fetch 10-minute GK2A raw image and upload to raw object storage.
    """
    conf = _get_conf(context)
    target_slot = _resolve_target_slot(context)
    area = str(conf.get("area") or get_gk2a_default_area()).lower()
    data_type = str(conf.get("data_type") or get_gk2a_data_type()).lower()
    sub_namespace = str(conf.get("sub_namespace") or get_gk2a_namespace()).strip("/")
    overwrite = bool(conf.get("overwrite", False))
    skip_download = bool(conf.get("skip_download", False))
    allow_fallback_slots = bool(conf.get("allow_fallback_slots", False))

    storage = SatelliteStorage.from_env()
    print(
        f"[Satellite Collector DAG] Phase 1: fetch_raw_frame "
        f"(slotKst={format_kst_iso(target_slot)}, slotUtc={format_utc_iso(target_slot)}, "
        f"area={area}, data_type={data_type}, namespace={sub_namespace}, "
        f"overwrite={overwrite}, skip_download={skip_download})"
    )

    raw_info = fetch_gk2a_raw_frame(
        target_time=target_slot,
        service_key=get_kma_service_key(),
        area=area,
        data_type=data_type,
        sub_namespace=sub_namespace,
        overwrite=overwrite,
        skip_download=skip_download,
        allow_fallback_slots=allow_fallback_slots,
        storage=storage,
    )
    print(
        f"[Satellite Collector DAG] Phase 1 complete: status={raw_info['status']}, "
        f"observedAt={raw_info['observedAt']}, rawKey={raw_info['rawKey']}, "
        f"size={raw_info['sizeBytes']}B ({raw_info['width']}x{raw_info['height']})"
    )
    return raw_info


def tile_and_publish_frame_task(**context) -> dict:
    """
    Phase 2: Slice raw GK2A image into East Asia 10°x10° Web Mercator tiles (matching VIIRS)
    and publish to public service storage.
    """
    conf = _get_conf(context)
    ti = context["ti"]
    raw_info = ti.xcom_pull(task_ids="fetch_raw_frame")
    if not raw_info:
        raise RuntimeError("No raw frame metadata received from fetch_raw_frame task.")

    d_lat_min, d_lat_max, d_lon_min, d_lon_max = get_gk2a_tile_bounds()
    lat_min = _opt_int(conf, "lat_min", d_lat_min)
    lat_max = _opt_int(conf, "lat_max", d_lat_max)
    lon_min = _opt_int(conf, "lon_min", d_lon_min)
    lon_max = _opt_int(conf, "lon_max", d_lon_max)
    tile_size = _opt_int(conf, "tile_size", get_gk2a_tile_size())
    tile_width = _opt_int(conf, "tile_width", get_gk2a_tile_width())
    threshold = _opt_int(conf, "threshold", 145)
    skip_empty = bool(conf.get("skip_empty", True))
    projection = str(conf.get("projection") or "auto")

    storage = SatelliteStorage.from_env()
    print(
        f"[Satellite Collector DAG] Phase 2: tile_and_publish_frame "
        f"(observedAt={raw_info['observedAt']}, bounds=lat[{lat_min},{lat_max}]/lon[{lon_min},{lon_max}], "
        f"tile_size={tile_size}deg, tile_width={tile_width}px)"
    )

    result = tile_and_publish_gk2a_frame(
        raw_info,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
        tile_size=tile_size,
        tile_width=tile_width,
        threshold=threshold,
        projection=projection,
        skip_empty=skip_empty,
        storage=storage,
    )
    print(
        f"[Satellite Collector DAG] Phase 2 complete: uploadedTiles={result['uploadedTiles']}, "
        f"skippedEmpty={result['skippedEmptyTiles']}, cloudCoveragePct={result['cloudCoveragePct']}%, "
        f"tilesManifest={result['tilesManifestPath']}, isLatest={result['isLatest']}"
    )
    return result


default_args = {
    "owner": "starlight",
    "depends_on_past": False,
    "retries": 4,
    "retry_delay": timedelta(minutes=2),
}

with DAG(
    dag_id="satellite_collector_dag",
    default_args=default_args,
    description=(
        "Operational GK2A satellite collector & East Asia 10°x10° tile publisher "
        "(runs every 10 minutes starting at 00:08 KST)"
    ),
    schedule_interval="8-59/10 * * * *",
    start_date=_KST_START_DATE,
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=True,
    tags=["satellite", "gk2a", "production", "kma", "east_asia"],
) as dag:

    fetch_raw_op = PythonOperator(
        task_id="fetch_raw_frame",
        python_callable=fetch_raw_frame_task,
    )

    tile_publish_op = PythonOperator(
        task_id="tile_and_publish_frame",
        python_callable=tile_and_publish_frame_task,
    )

    fetch_raw_op >> tile_publish_op
