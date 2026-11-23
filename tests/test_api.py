"""
Integration tests for FastAPI satellite endpoints and static file serving.
"""

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client():
    return TestClient(app)


def test_health_endpoint(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["storageExists"] is True


def test_static_and_api_meta_endpoints(client: TestClient):
    # 1. Direct StaticFiles access to latest_meta.json
    res_static = client.get("/storage/test/satellite/latest_meta.json")
    assert res_static.status_code == 200
    meta = res_static.json()
    assert meta["observedAt"] == "2026-11-23T13:40:00Z"
    assert meta["imagePath"] == "/storage/test/satellite/frames/2026/11/23/1340.png"
    assert meta["isMock"] is True
    assert "bounds" in meta

    # 2. API endpoint to test meta
    res_api = client.get("/api/test/satellite/meta")
    assert res_api.status_code == 200
    assert res_api.json()["imagePath"] == meta["imagePath"]

    # 3. Direct StaticFiles access to frame image (PNG)
    res_img = client.get("/storage/test/satellite/frames/2026/11/23/1340.png")
    assert res_img.status_code == 200
    assert res_img.headers["content-type"] in ["image/png", "application/octet-stream"]
    # PNG signature check: \x89PNG\r\n\x1a\n
    assert res_img.content[:8] == b"\x89PNG\r\n\x1a\n"

    # 4. Manifest query
    res_manifest = client.get("/api/satellite/manifests/2026-11-23?test=true")
    assert res_manifest.status_code == 200
    manifest = res_manifest.json()
    assert manifest["date"] == "2026-11-23"
    assert len(manifest["frames"]) >= 1
