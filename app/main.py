import os
import sys
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if str(ROOT_DIR / "packages") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "packages"))

from stays.spatial import load_stays_cached, get_top_nearest_stays

# Storage directory config:
# In Docker: /data/public (mounted as read-only)
# In local dev: ./local_storage/public
DEFAULT_STORAGE = os.getenv("STATIC_DIR", str(ROOT_DIR / "local_storage" / "public"))
STATIC_DIR = Path(DEFAULT_STORAGE).resolve()
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Starlight Stay API",
    description="FastAPI service for serving satellite imagery frames, light pollution tiles, and Bortle <= 5 clean stays.",
    version="0.2.0",
)

# CORS configuration
cors_origins_env = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000,*")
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

# Mount /storage to serve refined frames, manifests, tiles, nasa overlays, and latest_meta.json
app.mount("/storage", StaticFiles(directory=str(STATIC_DIR), check_dir=False), name="storage")


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "storagePath": str(STATIC_DIR),
        "storageExists": STATIC_DIR.exists(),
    }


@app.get("/api/satellite/meta")
def get_satellite_meta():
    """Returns the latest production satellite metadata."""
    meta_path = STATIC_DIR / "satellite" / "latest_meta.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Production satellite metadata not yet published.")
    with open(meta_path, "r", encoding="utf-8") as f:
        return json.load(f)


@app.get("/api/test/satellite/meta")
def get_test_satellite_meta():
    """Returns the latest test/mock satellite metadata."""
    meta_path = STATIC_DIR / "test" / "satellite" / "latest_meta.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Test satellite metadata not yet published.")
    with open(meta_path, "r", encoding="utf-8") as f:
        return json.load(f)


@app.get("/api/satellite/manifests/{date_str}")
def get_day_manifest(date_str: str, test: bool = False):
    """
    Returns day manifest for given date (e.g. '2026-11-23' or '2026/11/23').
    """
    clean_date = date_str.replace("-", "/")
    sub = "test/satellite" if test else "satellite"
    manifest_path = STATIC_DIR / sub / "manifests" / f"{clean_date}.json"

    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail=f"Manifest for {date_str} not found.")

    with open(manifest_path, "r", encoding="utf-8") as f:
        return json.load(f)


@app.get("/api/stays/nearby")
def get_nearby_stays_api(
    lat: float = Query(..., description="Center latitude"),
    lon: float = Query(..., description="Center longitude"),
    limit: int = Query(10, ge=1, le=50),
    max_bortle: int = Query(5, ge=1, le=9),
):
    """Returns top nearest Bortle <= max_bortle stays around (lat, lon)."""
    stays_path = STATIC_DIR / "stays" / "bortle5_stays_100.json"
    stays = load_stays_cached(stays_path)
    return get_top_nearest_stays(stays, lat, lon, limit=limit, max_bortle=max_bortle)


@app.get("/api/stays/{stay_id}")
def get_stay_detail_api(stay_id: str):
    stays_path = STATIC_DIR / "stays" / "bortle5_stays_100.json"
    stays = load_stays_cached(stays_path)
    for s in stays:
        if str(s.get("id")) == stay_id:
            return s
    raise HTTPException(status_code=404, detail=f"Stay {stay_id} not found.")


@app.get("/api/layers/config")
def get_layers_config_api():
    """Returns relative /storage paths and bounds for map overlay layers."""
    prod_meta = STATIC_DIR / "satellite" / "latest_meta.json"
    sat_meta_path = (
        "/storage/satellite/latest_meta.json"
        if prod_meta.exists()
        else "/storage/test/satellite/latest_meta.json"
    )
    return {
        "viirs": {
            "manifestPath": "/storage/tiles/tiles_manifest.json",
            "tileBasePath": "/storage/tiles",
        },
        "nasa": {
            "imagePath": "/storage/nasa/nasa_viirs_2025_korea.png",
            "bounds": {"south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0},
        },
        "satellite": {
            "metaPath": sat_meta_path,
        },
    }
