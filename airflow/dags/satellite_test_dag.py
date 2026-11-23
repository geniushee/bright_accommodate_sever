"""
Airflow DAG: Satellite Mock Test DAG (satellite_test_dag)
- Manual trigger (schedule_interval=None)
- Reuses mock satellite generation logic from fetch_kma_satellite.py
- Publishes to public/test/satellite/ with isMock=True
- Deduplicates frames for the same observation time
- Propagates exceptions so Airflow records failures cleanly
- Separates generation and storage/publishing phases
"""

import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from airflow import DAG
from airflow.operators.python import PythonOperator

# Import from shared package (packages/satellite)
try:
    from satellite.storage import SatelliteStorage, format_utc_iso, parse_utc_iso
    from satellite.collector import generate_mock_frame, publish_frame
    from satellite.processor import KO_BOUNDS
except ImportError:
    import sys
    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from satellite.storage import SatelliteStorage, format_utc_iso, parse_utc_iso
    from satellite.collector import generate_mock_frame, publish_frame
    from satellite.processor import KO_BOUNDS

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def _resolve_obs_time(context: dict) -> datetime:
    """Resolve observation time from DAG run conf or rounded execution time."""
    dag_run = context.get("dag_run")
    conf = dag_run.conf if dag_run else {}

    test_time_str = conf.get("test_time") if conf else None
    if test_time_str:
        return parse_utc_iso(test_time_str)

    # Default: logical_date or current UTC time rounded down to 10-minute slot
    base_dt = context.get("logical_date") or datetime.now(timezone.utc)
    base_minute = (base_dt.minute // 10) * 10
    return base_dt.replace(minute=base_minute, second=0, microsecond=0)


def generate_frame_task(**context) -> dict:
    """
    Phase 1: Frame Generation
    Generates synthetic cloud layer and saves to temporary staging location.
    """
    obs_time = _resolve_obs_time(context)
    obs_iso = format_utc_iso(obs_time)
    print(f"[Satellite Test DAG] Phase 1: Generating mock frame for UTC slot {obs_iso}")

    img, _ = generate_mock_frame(observed_at=obs_time, area="ko")

    # Save to staging area in raw storage
    data_root = os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT)
    staging_dir = Path(data_root) / "raw" / "staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    staging_file = staging_dir / f"mock_stage_{obs_time.strftime('%Y%m%d%H%M')}.png"

    img.save(staging_file, format="PNG")
    print(f"[Satellite Test DAG] Staged image at {staging_file}")

    return {
        "observed_at": obs_iso,
        "staging_path": str(staging_file),
    }


def publish_frame_task(**context) -> dict:
    """
    Phase 2: Storage & Publishing
    Atomically saves processed frame, updates manifest, and updates latest_meta.json.
    """
    ti = context["ti"]
    stage_info = ti.xcom_pull(task_ids="generate_frame")
    if not stage_info or "staging_path" not in stage_info:
        raise RuntimeError("No staging info received from generate_frame task.")

    obs_iso = stage_info["observed_at"]
    staging_path = Path(stage_info["staging_path"])
    if not staging_path.exists():
        raise FileNotFoundError(f"Staged file not found: {staging_path}")

    from PIL import Image
    img = Image.open(staging_path)
    obs_time = parse_utc_iso(obs_iso)

    data_root = os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT)
    storage = SatelliteStorage(data_root=data_root, url_prefix="/storage")

    print(f"[Satellite Test DAG] Phase 2: Publishing to public/test/satellite for {obs_iso}")
    publish_result = publish_frame(
        storage=storage,
        img=img,
        observed_at=obs_time,
        is_mock=True,
        sub_namespace="test/satellite",
        bounds=KO_BOUNDS,
    )

    # Clean up staging file
    try:
        staging_path.unlink()
    except OSError:
        pass

    print(f"[Satellite Test DAG] Successfully published: {publish_result}")
    return publish_result


default_args = {
    "owner": "starlight",
    "depends_on_past": False,
    "retries": 1,
    "retry_delay": timedelta(seconds=10),
}

with DAG(
    dag_id="satellite_test_dag",
    default_args=default_args,
    description="Test DAG generating and publishing mock GK2A satellite imagery to public/test/satellite/",
    schedule_interval=None,  # Manual trigger
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    tags=["satellite", "test", "mock"],
) as dag:

    generate_frame = PythonOperator(
        task_id="generate_frame",
        python_callable=generate_frame_task,
        provide_context=True,
    )

    publish_frame_op = PythonOperator(
        task_id="publish_frame",
        python_callable=publish_frame_task,
        provide_context=True,
    )

    generate_frame >> publish_frame_op
