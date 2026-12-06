"""
Airflow Manual DAG: NASA Black Marble VNP46A3 Collector (vnp46a3_collector_dag)
- Manual trigger only (schedule_interval=None)
- Uses NASA LAADS DAAC API v2 (https://ladsweb.modaps.eosdis.nasa.gov/tools-and-services/api-v2/quick-start-guide/)
- Task 1 (discover_vnp46a3_files):
    Queries /api/v2/content/details for VNP46A3 HDF5 granules within the requested
    geographic bounds (default: East Asia, lat 20..50, lon 100..150) and temporal range.
- Task 2 (download_vnp46a3_files):
    Streams each HDF5 file using Bearer token auth (NASA_EARTHDATA_TOKEN) and uploads
    it to raw storage (starlight-raw/viirs/{year}/{filename}) along with
    a run manifest JSON.

Trigger with optional config JSON (dag_run.conf):
{
  "year": 2025,
  "month": 1,
  "temporal_range": null,
  "region": "east_asia",
  "lat_min": null,
  "lat_max": null,
  "lon_min": null,
  "lon_max": null,
  "product": "VNP46A3",
  "archive_set": "5200",
  "raw_prefix": "viirs",
  "overwrite": false,
  "dry_run": false,
  "strict_tile_filter": true
}
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from settings import (
        get_vnp46a3_archive_set,
        get_vnp46a3_default_month,
        get_vnp46a3_default_year,
        get_vnp46a3_product,
        get_vnp46a3_raw_prefix,
    )
    from storage import get_storage_backend
    from vnp46a3.batch import discover_vnp46a3_granules, download_vnp46a3_granules
except ImportError:
    import sys

    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from settings import (
        get_vnp46a3_archive_set,
        get_vnp46a3_default_month,
        get_vnp46a3_default_year,
        get_vnp46a3_product,
        get_vnp46a3_raw_prefix,
    )
    from storage import get_storage_backend
    from vnp46a3.batch import discover_vnp46a3_granules, download_vnp46a3_granules

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def _get_conf(context: dict) -> dict:
    dag_run = context.get("dag_run")
    return (dag_run.conf or {}) if dag_run else {}


def _opt_float(conf: dict, key: str) -> float | None:
    val = conf.get(key)
    return None if val is None or val == "" else float(val)


def _opt_int(conf: dict, key: str, default: int | None = None) -> int | None:
    val = conf.get(key)
    if val is None or val == "":
        return default
    return int(val)


def discover_vnp46a3_files_task(**context) -> dict:
    conf = _get_conf(context)
    year = _opt_int(conf, "year", get_vnp46a3_default_year())
    month = _opt_int(conf, "month", get_vnp46a3_default_month())
    temporal_range = conf.get("temporal_range") or None
    region = conf.get("region") or None
    lat_min = _opt_float(conf, "lat_min")
    lat_max = _opt_float(conf, "lat_max")
    lon_min = _opt_float(conf, "lon_min")
    lon_max = _opt_float(conf, "lon_max")
    product = str(conf.get("product") or get_vnp46a3_product())
    archive_set = (
        str(conf["archive_set"])
        if "archive_set" in conf and conf["archive_set"] is not None
        else get_vnp46a3_archive_set()
    )
    strict_tile_filter = bool(conf.get("strict_tile_filter", True))

    print(
        f"[VNP46A3 DAG] Phase 1: discover_vnp46a3_files "
        f"(product={product}, archive_set={archive_set}, year={year}, month={month}, "
        f"temporal_range={temporal_range}, region={region}, "
        f"lat=[{lat_min},{lat_max}], lon=[{lon_min},{lon_max}])"
    )
    discovery = discover_vnp46a3_granules(
        year=year,
        month=month,
        temporal_range=temporal_range,
        region=region,
        lat_min=lat_min,
        lat_max=lat_max,
        lon_min=lon_min,
        lon_max=lon_max,
        product=product,
        archive_set=archive_set,
        strict_tile_filter=strict_tile_filter,
    )
    print(
        f"[VNP46A3 DAG] Phase 1 complete: discovered {discovery['totalGranules']} granules "
        f"across {len(discovery['targetTiles'])} target tiles ({discovery['bounds']})"
    )
    return discovery


def download_vnp46a3_files_task(**context) -> dict:
    conf = _get_conf(context)
    ti = context["ti"]
    discovery = ti.xcom_pull(task_ids="discover_vnp46a3_files")
    if not discovery:
        raise RuntimeError("No discovery payload received from discover_vnp46a3_files task.")

    raw_prefix = str(conf.get("raw_prefix") or get_vnp46a3_raw_prefix())
    overwrite = bool(conf.get("overwrite", False))
    dry_run = bool(conf.get("dry_run", False))

    backend = get_storage_backend(default_data_root=os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT))
    print(
        f"[VNP46A3 DAG] Phase 2: download_vnp46a3_files "
        f"(granules={discovery.get('totalGranules', 0)}, backend={backend.backend_name}, "
        f"raw_prefix={raw_prefix}, overwrite={overwrite}, dry_run={dry_run})"
    )
    result = download_vnp46a3_granules(
        discovery,
        raw_prefix=raw_prefix,
        overwrite=overwrite,
        dry_run=dry_run,
        backend=backend,
    )
    print(
        f"[VNP46A3 DAG] Phase 2 complete: downloaded={result['downloaded']}, "
        f"skipped={result['skippedExisting']}, manifest={result['manifestUri']}"
    )
    return result


with DAG(
    dag_id="vnp46a3_collector_dag",
    description="Manual batch: discover and download NASA Black Marble VNP46A3 HDF5 files by region via LAADS API v2 (default: East Asia)",
    schedule_interval=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    tags=["nasa", "vnp46a3", "black_marble", "laads", "manual"],
) as dag:

    discover_op = PythonOperator(
        task_id="discover_vnp46a3_files",
        python_callable=discover_vnp46a3_files_task,
    )

    download_op = PythonOperator(
        task_id="download_vnp46a3_files",
        python_callable=download_vnp46a3_files_task,
    )

    discover_op >> download_op
