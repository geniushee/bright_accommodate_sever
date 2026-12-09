"""
Airflow DAG: Clean Stays Collector DAG (stays_collector_dag)
- Synchronizes Bortle <= 5 accommodations from TourAPI (KorService2) using
  light pollution raster stored in raw object storage (world{year}.png)
- Publishes to public storage (stays/bortle5_stays_100.json) via StorageBackend
"""

import os
from datetime import datetime, timezone, timedelta
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from stays.collector import collect_and_publish_stays
    from storage import get_storage_backend
except ImportError:
    import sys

    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from stays.collector import collect_and_publish_stays
    from storage import get_storage_backend


def sync_stays_task(**context) -> dict:
    dag_run = context.get("dag_run")
    conf = (dag_run.conf or {}) if dag_run else {}

    service_key = os.getenv("TOUR_API_KEY", "")
    year = int(conf.get("year", 2025))
    target_limit = int(conf["target_limit"]) if "target_limit" in conf else None
    max_bortle = int(conf["max_bortle"]) if "max_bortle" in conf else None
    raw_key = conf.get("raw_key") or None
    area_codes_raw = conf.get("area_codes")
    area_codes = (
        [int(c) for c in area_codes_raw]
        if isinstance(area_codes_raw, list)
        else None
    )

    backend = get_storage_backend()
    return collect_and_publish_stays(
        service_key=service_key,
        target_limit=target_limit,
        year=year,
        raw_key=raw_key,
        backend=backend,
        max_bortle=max_bortle,
        area_codes=area_codes,
    )


default_args = {
    "owner": "starlight",
    "depends_on_past": False,
    "retries": 1,
    "retry_delay": timedelta(minutes=5),
}

with DAG(
    dag_id="stays_collector_dag",
    default_args=default_args,
    description="TourAPI Bortle <= 5 clean stays synchronization (daily)",
    schedule_interval="0 18 * * *",  # 03:00 KST (18:00 UTC)
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    is_paused_upon_creation=True,
    tags=["stays", "tourapi", "bortle"],
) as dag:

    sync_stays = PythonOperator(
        task_id="collect_and_publish_bortle5_stays",
        python_callable=sync_stays_task,
    )
