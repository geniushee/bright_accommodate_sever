import os
import sys
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "packages") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "packages"))

from sqlalchemy import text

from app.cache import asset_cache
from app.routers.assets import create_assets_router
from db import get_app_engine, is_app_db_configured
from settings import get_lp_tile_prefix, get_nasa_image_key
from stays.spatial import load_stays_from_backend, get_top_nearest_stays
from storage import LocalStorageBackend, StorageBackend, StorageConfig, get_storage_backend

# Storage directory config for local StaticFiles mount (used only when STORAGE_BACKEND=local)
DEFAULT_STORAGE = os.getenv("STATIC_DIR", str(ROOT_DIR / "local_storage" / "public"))
STATIC_DIR = Path(DEFAULT_STORAGE).resolve()


def _init_storage_backend() -> StorageBackend:
    cfg = StorageConfig.from_env(default_data_root=STATIC_DIR.parent)
    if cfg.backend == "local":
        STATIC_DIR.mkdir(parents=True, exist_ok=True)
        return LocalStorageBackend(data_root=STATIC_DIR.parent, url_prefix=cfg.local_url_prefix)
    return get_storage_backend(config=cfg)


storage_backend: StorageBackend = _init_storage_backend()

app = FastAPI(
    title="Starlight Stay API",
    description="FastAPI service for serving satellite imagery frames, light pollution tiles, and Bortle <= 5 clean stays.",
    version="0.3.0",
)

# CORS configuration (loaded from CORS_ORIGINS env var)
cors_origins_env = os.getenv("CORS_ORIGINS", "")
cors_origins = [orig.strip() for orig in cors_origins_env.split(",") if orig.strip()]
if not cors_origins:
    cors_origins = ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount /storage only in local backend mode (S3 mode serves directly from MinIO / R2)
if storage_backend.backend_name == "local":
    app.mount("/storage", StaticFiles(directory=str(STATIC_DIR), check_dir=False), name="storage")

app.include_router(create_assets_router(storage_backend))


@app.get("/health")
def health_check():
    db_status = "unconfigured"
    if is_app_db_configured():
        try:
            with get_app_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            db_status = "ok"
        except Exception as exc:
            db_status = f"error: {exc.__class__.__name__}"
    return {
        "status": "ok",
        "dbStatus": db_status,
        "cacheStats": asset_cache.stats(),
        "storageBackend": storage_backend.backend_name,
        "publicBaseUrl": storage_backend.public_url("health-check").rsplit("/health-check", 1)[0],
        "storagePath": str(STATIC_DIR),
        "storageExists": STATIC_DIR.exists(),
    }


@app.get("/api/satellite/meta")
def get_satellite_meta():
    """Returns the latest production satellite (cloud) metadata."""
    data = storage_backend.get_json("public", "cloud/latest_meta.json")
    if data is None:
        raise HTTPException(status_code=404, detail="Production satellite metadata not yet published.")
    return data


@app.get("/api/test/satellite/meta")
def get_test_satellite_meta():
    """Returns the latest test/mock satellite (cloud) metadata."""
    data = storage_backend.get_json("public", "test/cloud/latest_meta.json")
    if data is None:
        raise HTTPException(status_code=404, detail="Test satellite metadata not yet published.")
    return data


@app.get("/api/satellite/manifests/{date_str}")
def get_day_manifest(date_str: str, test: bool = False):
    """
    Returns day manifest for given date (e.g. '2026-11-23', '2026/11/23', or '20261123').
    """
    clean_date = date_str.replace("-", "").replace("/", "")
    sub = "test/cloud" if test else "cloud"
    data = storage_backend.get_json("public", f"{sub}/manifests/{clean_date}.json")
    if data is None:
        raise HTTPException(status_code=404, detail=f"Manifest for {date_str} not found.")
    return data


@app.get("/api/stays/nearby")
def get_nearby_stays_api(
    lat: float = Query(..., description="Center latitude"),
    lon: float = Query(..., description="Center longitude"),
    limit: int = Query(10, ge=1, le=50),
    max_bortle: int = Query(5, ge=1, le=9),
):
    """Returns top nearest Bortle <= max_bortle stays around (lat, lon)."""
    stays = load_stays_from_backend(storage_backend)
    return get_top_nearest_stays(stays, lat, lon, limit=limit, max_bortle=max_bortle)


@app.get("/api/stays/{stay_id}")
def get_stay_detail_api(stay_id: str):
    stays = load_stays_from_backend(storage_backend)
    for s in stays:
        if str(s.get("id")) == stay_id:
            return s
    raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")


@app.get("/api/layers/config")
def get_layers_config_api():
    """Returns serving URLs/paths and bounds for map overlay layers."""
    has_prod_meta = storage_backend.exists("public", "cloud/latest_meta.json")
    sat_meta_key = (
        "cloud/latest_meta.json"
        if has_prod_meta
        else "test/cloud/latest_meta.json"
    )
    tile_prefix = get_lp_tile_prefix()
    tile_manifest_url = storage_backend.public_url(f"{tile_prefix}/tiles_manifest.json")
    tile_base_url = tile_manifest_url.rsplit("/tiles_manifest.json", 1)[0]
    return {
        "storageBackend": storage_backend.backend_name,
        "viirs": {
            "manifestPath": tile_manifest_url,
            "tileBasePath": tile_base_url,
        },
        "nasa": {
            "imagePath": storage_backend.public_url(get_nasa_image_key()),
            "bounds": {"south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0},
        },
        "satellite": {
            "metaPath": storage_backend.public_url(sat_meta_key),
        },
    }
