"""
Airflow Manual DAG: World Light Pollution Atlas Batch (light_pollution_dag)
- Manual trigger only (schedule_interval=None)
- Task 1 (ingest_world_raw):
    Downloads borderless full-resolution (1/120 deg, 43200x16800) world map PNG
    from https://djlorenz.github.io/astronomy/lp/ and stores it in raw storage
    (starlight-raw/lightpollution/world{year}.png).
- Task 2 (generate_world_tiles):
    Reads raw PNG from raw storage, splits the full world (-65..75, -180..180)
    into 10°x10° Web Mercator RGBA PNG tiles ({year}_tile_{lat}_{lon}.png),
    and uploads tiles + tiles_manifest.json to public storage (starlight-public/lightpollution/*).

Trigger with optional config JSON (dag_run.conf):
{
  "year": 2025,
  "source_url": null,
  "skip_download": false,
  "tile_size": 10,
  "lat_min": -65,
  "lat_max": 75,
  "lon_min": -180,
  "lon_max": 180,
  "tile_prefix": "lightpollution"
}
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from light_pollution.batch import ingest_world_raw
    from light_pollution.processor import generate_world_viirs_tiles
    from settings import (
        get_lp_bounds,
        get_lp_default_year,
        get_lp_tile_prefix,
        get_lp_tile_size,
    )
    from storage import get_storage_backend
except ImportError:
    import sys

    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from light_pollution.batch import ingest_world_raw
    from light_pollution.processor import generate_world_viirs_tiles
    from settings import (
        get_lp_bounds,
        get_lp_default_year,
        get_lp_tile_prefix,
        get_lp_tile_size,
    )
    from storage import get_storage_backend

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def _get_conf(context: dict) -> dict:
    dag_run = context.get("dag_run")
    return (dag_run.conf or {}) if dag_run else {}


def ingest_world_raw_task(**context) -> dict:
    conf = _get_conf(context)
    year = int(conf.get("year", get_lp_default_year()))
    index_url = conf.get("index_url") or None
    source_url = conf.get("source_url") or None
    skip_download = bool(conf.get("skip_download", False))
    require_full_res = bool(conf.get("require_full_res", True))

    backend = get_storage_backend(default_data_root=os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT))
    print(
        f"[Light Pollution DAG] Phase 1: ingest_world_raw "
        f"(year={year}, backend={backend.backend_name}, skip_download={skip_download})"
    )
    result = ingest_world_raw(
        year=year,
        index_url=index_url,
        source_url=source_url,
        skip_download=skip_download,
        require_full_res=require_full_res,
        backend=backend,
    )
    print(f"[Light Pollution DAG] Phase 1 complete: {result}")
    return result


def generate_world_tiles_task(**context) -> dict:
    conf = _get_conf(context)
    ti = context["ti"]
    ingest_info = ti.xcom_pull(task_ids="ingest_world_raw") or {}
    default_lat_min, default_lat_max, default_lon_min, default_lon_max = get_lp_bounds()

    year = int(conf.get("year", ingest_info.get("year", get_lp_default_year())))
    raw_key = str(ingest_info.get("rawKey") or f"lightpollution/world{year}.png")
    source_url = str(ingest_info.get("sourceUrl") or conf.get("source_url") or "")
    tile_size = int(conf.get("tile_size", get_lp_tile_size()))
    lat_min = int(conf.get("lat_min", default_lat_min))
    lat_max = int(conf.get("lat_max", default_lat_max))
    lon_min = int(conf.get("lon_min", default_lon_min))
    lon_max = int(conf.get("lon_max", default_lon_max))
    tile_prefix = str(conf.get("tile_prefix", get_lp_tile_prefix()))

    backend = get_storage_backend(default_data_root=os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT))
    print(
        f"[Light Pollution DAG] Phase 2: generate_world_tiles "
        f"(raw_key={raw_key}, lat=[{lat_min},{lat_max}], lon=[{lon_min},{lon_max}], tile_size={tile_size})"
    )
    result = generate_world_viirs_tiles(
        raw_key=raw_key,
        backend=backend,
        year=year,
        source_url=source_url,
        tile_size=tile_size,
        lat_min_bound=lat_min,
        lat_max_bound=lat_max,
        lon_min_bound=lon_min,
        lon_max_bound=lon_max,
        tile_prefix=tile_prefix,
    )
    print(f"[Light Pollution DAG] Phase 2 complete: {result}")
    return result


with DAG(
    dag_id="light_pollution_dag",
    description="Manual batch: download borderless full-res world light pollution map, generate 10-deg tiles, and upload to object storage",
    schedule_interval=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    tags=["light_pollution", "viirs", "world", "manual"],
) as dag:

    ingest_op = PythonOperator(
        task_id="ingest_world_raw",
        python_callable=ingest_world_raw_task,
    )

    tile_op = PythonOperator(
        task_id="generate_world_tiles",
        python_callable=generate_world_tiles_task,
    )

    ingest_op >> tile_op
