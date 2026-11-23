"""
Airflow DAG: Satellite Collector DAG (satellite_collector_dag)
- Scheduled to run every 10 minutes (*/10 * * * *)
- Acquires real GK2A imagery from KMA
- In case of failure: immediately raises exception and fails DAG task.
  DO NOT fall back to synthetic mock images in production storage.
- Separates fetch and storage/publishing phases.
"""

import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from satellite.storage import SatelliteStorage, format_utc_iso, parse_utc_iso
    from satellite.collector import fetch_kma_frame, publish_frame
    from satellite.processor import KO_BOUNDS
except ImportError:
    import sys
    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from satellite.storage import SatelliteStorage, format_utc_iso, parse_utc_iso
    from satellite.collector import fetch_kma_frame, publish_frame
    from satellite.processor import KO_BOUNDS

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def fetch_frame_task(**context) -> dict:
    """
    Phase 1: Fetch from KMA.
    Raises RuntimeError on failure. Does NOT substitute mock data.
    """
    service_key = os.getenv("KMA_SERVICE_KEY", "")
    print("[Satellite Collector DAG] Phase 1: Fetching latest GK2A observation from KMA...")

    raw_bytes, processed_img, obs_dt = fetch_kma_frame(
        service_key=service_key,
        area="ko",
        data_type="ir105",
    )

    data_root = os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT)
    staging_dir = Path(data_root) / "raw" / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    ts_str = obs_dt.strftime("%Y%m%d%H%M")
    staging_img = staging_dir / f"real_{ts_str}.png"
    staging_raw = staging_dir / f"real_{ts_str}.raw"

    processed_img.save(staging_img, format="PNG")
    with open(staging_raw, "wb") as f:
        f.write(raw_bytes)

    return {
        "observed_at": format_utc_iso(obs_dt),
        "staging_img": str(staging_img),
        "staging_raw": str(staging_raw),
    }


def publish_frame_task(**context) -> dict:
    """
    Phase 2: Publish to production storage (public/satellite/...).
    """
    ti = context["ti"]
    stage_info = ti.xcom_pull(task_ids="fetch_frame")
    if not stage_info:
        raise RuntimeError("No staging info received from fetch_frame task.")

    obs_iso = stage_info["observed_at"]
    staging_img = Path(stage_info["staging_img"])
    staging_raw = Path(stage_info["staging_raw"])

    from PIL import Image
    img = Image.open(staging_img)
    with open(staging_raw, "rb") as f:
        raw_bytes = f.read()

    obs_time = parse_utc_iso(obs_iso)
    data_root = os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT)
    storage = SatelliteStorage(data_root=data_root, url_prefix="/storage")

    print(f"[Satellite Collector DAG] Phase 2: Publishing to public/satellite for {obs_iso}")
    publish_result = publish_frame(
        storage=storage,
        img=img,
        observed_at=obs_time,
        is_mock=False,
        sub_namespace="satellite",
        bounds=KO_BOUNDS,
        raw_bytes=raw_bytes,
    )

    # Clean up staging files
    for p in (staging_img, staging_raw):
        try:
            p.unlink()
        except OSError:
            pass

    return publish_result


default_args = {
    "owner": "starlight",
    "depends_on_past": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
}

with DAG(
    dag_id="satellite_collector_dag",
    default_args=default_args,
    description="Operational GK2A satellite imagery collector (10 min interval)",
    schedule_interval="*/10 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    is_paused_upon_creation=True,  # Paused by default until activated
    tags=["satellite", "production", "kma"],
) as dag:

    fetch_op = PythonOperator(
        task_id="fetch_frame",
        python_callable=fetch_frame_task,
        provide_context=True,
    )

    publish_op = PythonOperator(
        task_id="publish_frame",
        python_callable=publish_frame_task,
        provide_context=True,
    )

    fetch_op >> publish_op
