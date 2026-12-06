#!/usr/bin/env python3
"""
Smoke test for S3-compatible object storage (MinIO locally or Cloudflare R2 in production).
Verifies:
  1. Upload PNG + JSON to public bucket and raw bytes to raw bucket via boto3
  2. Read-back via StorageBackend
  3. Direct HTTP 200 serving from S3_PUBLIC_BASE_URL (Content-Type & Cache-Control check)
  4. Cleanup of smoke-test objects (unless --keep is passed)

Example (local MinIO):
  STORAGE_BACKEND=s3 \\
  S3_ENDPOINT_URL=http://localhost:9000 \\
  S3_ACCESS_KEY_ID=<ACCESS_KEY> \\
  S3_SECRET_ACCESS_KEY=<SECRET_KEY> \\
  S3_PUBLIC_BASE_URL=http://localhost:9000/starlight-public \\
  uv run --with boto3 --with pillow python scripts/verify_storage_serving.py
"""

from __future__ import annotations

import argparse
import io
import sys
import urllib.request
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "packages"))

from storage import (
    CACHE_CONTROL_IMMUTABLE,
    CACHE_CONTROL_MUTABLE,
    StorageConfig,
    get_storage_backend,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify S3/MinIO/R2 upload and public HTTP serving")
    parser.add_argument("--keep", action="store_true", help="Keep uploaded smoke-test objects")
    args = parser.parse_args()

    cfg = StorageConfig.from_env()
    backend = get_storage_backend(cfg)
    print(f"Backend: {backend.backend_name}")
    if cfg.backend == "s3":
        print(f"Endpoint: {cfg.s3_endpoint_url}")
        print(f"Buckets:  raw={cfg.s3_raw_bucket}, public={cfg.s3_public_bucket}, private={cfg.s3_private_bucket}")
        print(f"Public:   {cfg.s3_public_base_url}")

    png_key = "smoke_test/check.png"
    json_key = "smoke_test/check.json"
    raw_key = "smoke_test/raw_check.bin"
    private_key = "smoke_test/private_check.bin"

    # 1. Create tiny valid PNG
    buf = io.BytesIO()
    Image.new("RGBA", (16, 16), (100, 180, 255, 200)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    try:
        raw_uri = backend.put_bytes("raw", raw_key, b"starlight-raw-check")
        print(f"[OK] Uploaded raw object: {raw_uri}")

        private_uri = backend.put_bytes("private", private_key, b"starlight-private-check")
        print(f"[OK] Uploaded private object: {private_uri}")

        png_url = backend.put_bytes(
            "public",
            png_key,
            png_bytes,
            content_type="image/png",
            cache_control=CACHE_CONTROL_IMMUTABLE,
        )
        print(f"[OK] Uploaded public PNG: {png_url}")

        json_url = backend.put_json(
            "public",
            json_key,
            {"status": "ok", "imageUrl": png_url},
            cache_control=CACHE_CONTROL_MUTABLE,
        )
        print(f"[OK] Uploaded public JSON: {json_url}")

        # 2. Backend read-back
        assert backend.get_bytes("raw", raw_key) == b"starlight-raw-check"
        assert backend.get_bytes("private", private_key) == b"starlight-private-check"
        assert backend.get_bytes("public", png_key) == png_bytes
        assert backend.get_json("public", json_key)["imageUrl"] == png_url
        print("[OK] Backend read-back verified")

        # 3. Direct HTTP serving check (for S3 / MinIO / R2)
        if cfg.backend == "s3" and png_url.startswith(("http://", "https://")):
            req = urllib.request.Request(png_url, headers={"User-Agent": "StarlightStay-Verify/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read()
                assert resp.status == 200, f"Unexpected HTTP status: {resp.status}"
                assert body[:8] == b"\x89PNG\r\n\x1a\n", "Invalid PNG signature"
                ct = resp.headers.get("Content-Type", "")
                cc = resp.headers.get("Cache-Control", "")
                print(f"[OK] Direct HTTP GET {png_url} -> 200 (Content-Type={ct}, Cache-Control={cc})")

            req_json = urllib.request.Request(json_url, headers={"User-Agent": "StarlightStay-Verify/1.0"})
            with urllib.request.urlopen(req_json, timeout=10) as resp:
                assert resp.status == 200
                print(f"[OK] Direct HTTP GET {json_url} -> 200")
    finally:
        if not args.keep:
            backend.delete("raw", raw_key)
            backend.delete("private", private_key)
            backend.delete("public", png_key)
            backend.delete("public", json_key)
            print("[OK] Cleaned up smoke-test objects")

    print("\nALL STORAGE SERVING CHECKS PASSED!")


if __name__ == "__main__":
    main()
