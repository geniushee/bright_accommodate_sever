import os
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Storage directory config:
# In Docker: /data/public (mounted as read-only)
# In local dev: ./local_storage/public
DEFAULT_STORAGE = os.getenv("STATIC_DIR", str(Path(__file__).resolve().parent.parent / "local_storage" / "public"))
STATIC_DIR = Path(DEFAULT_STORAGE).resolve()
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Starlight Stay Satellite API",
    description="FastAPI service for serving satellite imagery frames, manifests, and latest metadata.",
    version="0.1.0",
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

# Mount /storage to serve refined frames, manifests, and latest_meta.json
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
