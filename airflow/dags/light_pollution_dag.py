"""
Airflow DAG: Light Pollution Raster & NASA Black Marble Processor (light_pollution_dag)
- Manual trigger DAG (schedule_interval=None)
- Converts raw/light_pollution/asia2025.png -> public/tiles/*
- Converts raw/light_pollution/VNP46A4...h5 -> public/nasa/*
"""

import os
from datetime import datetime, timezone
from airflow import DAG
from airflow.operators.python import PythonOperator

try:
    from light_pollution.processor import process_nasa_black_marble_h5, generate_viirs_grid_tiles
except ImportError:
    import sys
    sys.path.insert(0, "/opt/airflow/packages")
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "packages")))
    from light_pollution.processor import process_nasa_black_marble_h5, generate_viirs_grid_tiles

DEFAULT_DATA_ROOT = os.getenv("DATA_ROOT", "/data")


def run_nasa_h5_task(**_context) -> dict:
    return process_nasa_black_marble_h5(data_root=os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT))


def run_viirs_tiles_task(**_context) -> dict:
    return generate_viirs_grid_tiles(data_root=os.getenv("DATA_ROOT", DEFAULT_DATA_ROOT))


with DAG(
    dag_id="light_pollution_dag",
    description="Manual raster processing for VIIRS 10-deg tiles and NASA Black Marble H5",
    schedule_interval=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    tags=["light_pollution", "viirs", "nasa"],
) as dag:

    process_nasa_h5 = PythonOperator(
        task_id="process_nasa_black_marble_h5",
        python_callable=run_nasa_h5_task,
    )

    generate_viirs_tiles = PythonOperator(
        task_id="generate_viirs_grid_tiles",
        python_callable=run_viirs_tiles_task,
    )

    [process_nasa_h5, generate_viirs_tiles]
