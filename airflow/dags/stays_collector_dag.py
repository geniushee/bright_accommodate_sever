"""
Airflow DAG: Clean Stays Collector DAG (stays_collector_dag)
- Synchronizes Bortle <= 5 accommodations from TourAPI (KorService2) using asia2025.png raster
- Publishes atomically to /data/public/stays/bortle5_stays_100.json
"""

import os
from datetime import datetime, timezone, timedelta
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from stays.collector import collect_and_publish_stays
except ImportError:
    import sys
    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from stays.collector import collect_and_publish_stays

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def sync_stays_task(**_context) -> dict:
    service_key = os.getenv("TOUR_API_KEY", "")
    data_root = os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT)
    return collect_and_publish_stays(service_key=service_key, data_root=data_root, target_limit=100)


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
