"""
Unit tests for packages.storage (StorageConfig, LocalStorageBackend, S3StorageBackend),
SatelliteStorage over S3, and FastAPI layer/stay endpoints with S3 backend.
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
import pytest
from PIL import Image

from packages.storage import (
    CACHE_CONTROL_IMMUTABLE,
    CACHE_CONTROL_MUTABLE,
    LocalStorageBackend,
    S3StorageBackend,
    StorageConfig,
    get_storage_backend,
    normalize_key,
)
from packages.satellite.storage import SatelliteStorage
from packages.satellite.processor import KO_BOUNDS


class _FakeClientError(Exception):
    def __init__(self, code: str, status: int = 404):
        super().__init__(code)
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class _FakeS3Client:
    """In-memory stand-in for boto3 S3 client."""

    def __init__(self):
        self.objects: dict[tuple[str, str], dict] = {}

    def put_object(self, **kwargs):
        bucket = kwargs["Bucket"]
        key = kwargs["Key"]
        body = kwargs["Body"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.objects[(bucket, key)] = {
            "Body": body,
            "ContentType": kwargs.get("ContentType"),
            "CacheControl": kwargs.get("CacheControl"),
        }
        return {"ETag": '"fake-etag"'}

    def get_object(self, Bucket: str, Key: str):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise _FakeClientError("NoSuchKey", 404)
        return {
            "Body": io.BytesIO(item["Body"]),
            "ContentType": item["ContentType"],
            "CacheControl": item["CacheControl"],
        }

    def head_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise _FakeClientError("404", 404)
        return {"ContentLength": len(self.objects[(Bucket, Key)]["Body"])}

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        return {}


def test_normalize_key_rejects_traversal():
    assert normalize_key("/cloud/20261205/1340.png") == "cloud/20261205/1340.png"
    assert normalize_key("lightpollution\\2025_tile_35_120.png") == "lightpollution/2025_tile_35_120.png"
    with pytest.raises(ValueError):
        normalize_key("../secret.txt")


def test_storage_config_from_env_minio_and_r2(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://minio:9000")
    monkeypatch.setenv("S3_REGION", "us-east-1")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("S3_RAW_BUCKET", "starlight-raw")
    monkeypatch.setenv("S3_PUBLIC_BUCKET", "starlight-public")
    monkeypatch.setenv("S3_PRIVATE_BUCKET", "starlight-private")
    monkeypatch.delenv("S3_PUBLIC_BASE_URL", raising=False)

    cfg = StorageConfig.from_env()
    assert cfg.backend == "s3"
    assert cfg.s3_private_bucket == "starlight-private"
    assert cfg.s3_public_base_url == "http://minio:9000/starlight-public"

    # Cloudflare R2 style
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://abc123.r2.cloudflarestorage.com")
    monkeypatch.setenv("S3_REGION", "auto")
    monkeypatch.setenv("S3_PUBLIC_BASE_URL", "https://cdn.starlight.example/")
    r2_cfg = StorageConfig.from_env()
    assert r2_cfg.s3_region == "auto"
    assert r2_cfg.s3_public_base_url == "https://cdn.starlight.example"


def test_local_storage_backend_roundtrip(tmp_path: Path):
    backend = LocalStorageBackend(data_root=tmp_path, url_prefix="/storage")
    assert backend.backend_name == "local"
    assert (tmp_path / "raw").is_dir()
    assert (tmp_path / "public").is_dir()
    assert (tmp_path / "private").is_dir()

    url = backend.put_bytes("public", "viirs/202501_tile_030_120.png", b"\x89PNG\r\n\x1a\n123")
    assert url == "/storage/viirs/202501_tile_030_120.png"
    assert backend.exists("public", "viirs/202501_tile_030_120.png")
    assert backend.get_bytes("public", "viirs/202501_tile_030_120.png") == b"\x89PNG\r\n\x1a\n123"

    priv_path = backend.put_bytes("private", "internal/secret.bin", b"private-payload")
    assert priv_path == str((tmp_path / "private" / "internal" / "secret.bin").resolve())
    assert backend.get_bytes("private", "internal/secret.bin") == b"private-payload"

    backend.put_json("public", "stays/sample.json", [{"id": "1"}])
    assert backend.get_json("public", "stays/sample.json") == [{"id": "1"}]

    backend.delete("public", "viirs/202501_tile_030_120.png")
    assert not backend.exists("public", "viirs/202501_tile_030_120.png")
    assert backend.get_bytes("public", "viirs/202501_tile_030_120.png") is None


def test_s3_storage_backend_routing_and_headers():
    fake_client = _FakeS3Client()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_private_bucket="starlight-private",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    backend = S3StorageBackend(cfg, client=fake_client)

    raw_uri = backend.put_bytes("raw", "cloud/20261205/0300.png", b"raw-bytes")
    assert raw_uri == "s3://starlight-raw/cloud/20261205/0300.png"
    assert ("starlight-raw", "cloud/20261205/0300.png") in fake_client.objects

    priv_uri = backend.put_bytes("private", "internal/report.json", b"{}")
    assert priv_uri == "s3://starlight-private/internal/report.json"
    assert ("starlight-private", "internal/report.json") in fake_client.objects

    pub_url = backend.put_bytes(
        "public",
        "lightpollution/2025_tile_35_120.png",
        b"png-bytes",
        cache_control=CACHE_CONTROL_IMMUTABLE,
    )
    assert pub_url == "http://localhost:9000/starlight-public/lightpollution/2025_tile_35_120.png"
    stored = fake_client.objects[("starlight-public", "lightpollution/2025_tile_35_120.png")]
    assert stored["ContentType"] == "image/png"
    assert stored["CacheControl"] == CACHE_CONTROL_IMMUTABLE

    assert backend.exists("public", "lightpollution/2025_tile_35_120.png")
    assert not backend.exists("public", "lightpollution/missing.png")
    assert backend.get_bytes("public", "lightpollution/missing.png") is None


def test_s3_and_local_streaming_file_transfer(tmp_path: Path):
    src = tmp_path / "large.h5"
    src.write_bytes(b"HDF5-mock-payload" * 100)

    # Local backend streaming upload/download
    local_backend = LocalStorageBackend(data_root=tmp_path / "store")
    local_backend.upload_file("raw", "viirs/large.h5", src)
    dst_local = tmp_path / "out_local.h5"
    assert local_backend.download_to_file("raw", "viirs/large.h5", dst_local) is True
    assert dst_local.read_bytes() == src.read_bytes()
    assert local_backend.download_to_file("raw", "viirs/missing.h5", tmp_path / "nope.h5") is False

    # S3 backend streaming upload_file / download_to_file
    fake_client = _FakeS3Client()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_private_bucket="starlight-private",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    s3_backend = S3StorageBackend(cfg, client=fake_client)
    uri = s3_backend.upload_file("raw", "viirs/large.h5", src, content_type="application/x-hdf5")
    assert uri == "s3://starlight-raw/viirs/large.h5"
    dst_s3 = tmp_path / "out_s3.h5"
    assert s3_backend.download_to_file("raw", "viirs/large.h5", dst_s3) is True
    assert dst_s3.read_bytes() == src.read_bytes()
    assert s3_backend.download_to_file("raw", "viirs/missing.h5", tmp_path / "nope2.h5") is False


def test_satellite_storage_with_s3_backend_and_pointer_protection():
    fake_client = _FakeS3Client()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_private_bucket="starlight-private",
        s3_public_base_url="https://cdn.starlight.example",
    )
    s3_backend = S3StorageBackend(cfg, client=fake_client)
    sat_storage = SatelliteStorage(backend=s3_backend)

    img = Image.new("RGBA", (32, 32), (255, 255, 255, 180))
    t_newer = datetime(2026, 12, 5, 3, 50, tzinfo=timezone.utc)
    t_older = datetime(2026, 12, 5, 3, 40, tzinfo=timezone.utc)

    raw_ref = sat_storage.save_raw_frame(b"raw-gk2a", t_newer, sub_namespace="cloud")
    assert raw_ref == "s3://starlight-raw/cloud/20261205/0350.png"

    res_newer = sat_storage.save_public_frame(
        img=img,
        observed_at=t_newer,
        sub_namespace="cloud",
        bounds=KO_BOUNDS,
        is_mock=False,
    )
    assert res_newer["isLatest"] is True
    assert res_newer["imagePath"] == "https://cdn.starlight.example/cloud/20261205/0350.png"

    # Verify tiled naming helper (hhmi24_tile_xxx_yyy.png)
    assert sat_storage.get_frame_subpath(t_newer, tile_x="030", tile_y="120") == "20261205/0350_tile_030_120.png"

    # Verify Cache-Control on immutable frame vs mutable latest_meta.json
    frame_obj = fake_client.objects[("starlight-public", "cloud/20261205/0350.png")]
    meta_obj = fake_client.objects[("starlight-public", "cloud/latest_meta.json")]
    assert frame_obj["CacheControl"] == CACHE_CONTROL_IMMUTABLE
    assert meta_obj["CacheControl"] == CACHE_CONTROL_MUTABLE

    # Backfill older frame -> latest_meta must NOT regress
    res_older = sat_storage.save_public_frame(
        img=img,
        observed_at=t_older,
        sub_namespace="cloud",
        bounds=KO_BOUNDS,
        is_mock=False,
    )
    assert res_older["isLatest"] is False

    latest_meta = s3_backend.get_json("public", "cloud/latest_meta.json")
    assert latest_meta["observedAt"] == "2026-12-05T03:50:00Z"

    manifest = s3_backend.get_json("public", "cloud/manifests/20261205.json")
    assert manifest["count"] == 2
    assert [f["observedAt"] for f in manifest["frames"]] == [
        "2026-12-05T03:40:00Z",
        "2026-12-05T03:50:00Z",
    ]


def test_fastapi_endpoints_with_s3_backend(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main_mod

    fake_client = _FakeS3Client()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_private_bucket="starlight-private",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    s3_backend = S3StorageBackend(cfg, client=fake_client)
    s3_backend.put_json(
        "public",
        "cloud/latest_meta.json",
        {
            "observedAt": "2026-12-05T03:50:00Z",
            "imagePath": "http://localhost:9000/starlight-public/cloud/20261205/0350.png",
            "isMock": False,
        },
    )
    s3_backend.put_json(
        "public",
        "stays/bortle5_stays_100.json",
        [
            {
                "id": "stay-1",
                "title": "별빛 캠핑장",
                "lat": 37.1837,
                "lon": 128.4619,
                "bortle": 3,
                "areacode": "32",
                "sigungucode": "8",
            }
        ],
    )

    monkeypatch.setattr(main_mod, "storage_backend", s3_backend)
    monkeypatch.delenv("LP_TILE_PREFIX", raising=False)
    client = TestClient(main_mod.app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["storageBackend"] == "s3"
    assert r_health.json()["publicBaseUrl"] == "http://localhost:9000/starlight-public"

    r_layers = client.get("/api/layers/config")
    assert r_layers.status_code == 200
    layers = r_layers.json()
    assert layers["satellite"]["metaPath"] == "http://localhost:9000/starlight-public/cloud/latest_meta.json"
    assert layers["viirs"]["tileBasePath"] == "http://localhost:9000/starlight-public/lightpollution"

    r_meta = client.get("/api/satellite/meta")
    assert r_meta.status_code == 200
    assert r_meta.json()["observedAt"] == "2026-12-05T03:50:00Z"

    r_stays = client.get("/api/stays/nearby?lat=37.18&lon=128.46&limit=5")
    assert r_stays.status_code == 200
    assert len(r_stays.json()) == 1
    assert r_stays.json()[0]["id"] == "stay-1"
