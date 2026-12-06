"""
Unit tests for NASA LAADS DAAC API v2 VNP46A3 client and manual batch orchestrator.
Compatible with both `pytest` and stdlib `python3 -m unittest`.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from packages.settings import get_laads_api_token
from packages.storage import S3StorageBackend, StorageConfig
from packages.vnp46a3.batch import run_vnp46a3_batch
from packages.vnp46a3.client import (
    HDF5_SIGNATURE,
    _PosixCksum,
    bounds_to_tiles,
    build_details_url,
    build_temporal_range,
    download_vnp46a3_file,
    format_laads_bbox,
    parse_vnp46_filename,
    resolve_region_bounds,
    search_vnp46a3_files,
    tile_to_bounds,
)


class _FakeErr(Exception):
    def __init__(self, code: str = "NoSuchKey"):
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 404}}


class _FakeS3:
    def __init__(self):
        self.objects: dict[tuple[str, str], dict] = {}

    def put_object(self, **kw):
        self.objects[(kw["Bucket"], kw["Key"])] = kw

    def get_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise _FakeErr()
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)]["Body"])}

    def head_object(self, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise _FakeErr("404")
        return {}

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)


def _make_fake_backend() -> tuple[_FakeS3, S3StorageBackend]:
    fake_s3 = _FakeS3()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    return fake_s3, S3StorageBackend(cfg, client=fake_s3)


class TestVnp46a3ClientAndBatch(unittest.TestCase):
    def test_laads_token_reads_nasa_earthdata_token(self):
        with mock.patch.dict(
            os.environ,
            {"NASA_EARTHDATA_TOKEN": "jwt-earthdata-123"},
            clear=True,
        ):
            self.assertEqual(get_laads_api_token(), "jwt-earthdata-123")

        with mock.patch.dict(
            os.environ,
            {"NASA_EARTHDATA_TOKEN": "Bearer jwt-earthdata-456"},
            clear=True,
        ):
            self.assertEqual(get_laads_api_token(), "jwt-earthdata-456")

        with mock.patch.dict(
            os.environ,
            {"LAADS_API_TOKEN": "fallback-laads-789"},
            clear=True,
        ):
            self.assertEqual(get_laads_api_token(), "fallback-laads-789")

    def test_default_region_is_east_asia_and_tiles_match(self):
        env_clear = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("VNP46A3_")
        }
        with mock.patch.dict(os.environ, env_clear, clear=True):
            bounds = resolve_region_bounds()
        self.assertEqual(bounds, (20.0, 50.0, 100.0, 150.0))

        tiles = bounds_to_tiles(*bounds)
        self.assertEqual(len(tiles), 15)
        self.assertIn("h30v05", tiles)  # Korea (30..40N, 120..130E)
        self.assertIn("h28v06", tiles)  # SW East Asia (20..30N, 100..110E)
        self.assertIn("h32v04", tiles)  # NE East Asia (40..50N, 140..150E)
        self.assertNotIn("h27v05", tiles)
        self.assertNotIn("h33v05", tiles)

    def test_region_preset_and_explicit_override(self):
        self.assertEqual(resolve_region_bounds(region="korea"), (30.0, 40.0, 120.0, 130.0))
        self.assertEqual(
            resolve_region_bounds(region="east_asia", lat_min=30, lat_max=40),
            (30.0, 40.0, 100.0, 150.0),
        )
        with self.assertRaises(ValueError):
            resolve_region_bounds(region="unknown_region")
        with self.assertRaises(ValueError):
            resolve_region_bounds(lat_min=50, lat_max=20)

    def test_non_finite_coordinates_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                resolve_region_bounds(lat_min=bad, lat_max=40, lon_min=120, lon_max=130)
            with self.assertRaises(ValueError):
                resolve_region_bounds(lat_min=30, lat_max=bad, lon_min=120, lon_max=130)
            with self.assertRaises(ValueError):
                resolve_region_bounds(lat_min=30, lat_max=40, lon_min=bad, lon_max=130)
            with self.assertRaises(ValueError):
                resolve_region_bounds(lat_min=30, lat_max=40, lon_min=120, lon_max=bad)
            with self.assertRaises(ValueError):
                bounds_to_tiles(bad, 40, 120, 130)
            with self.assertRaises(ValueError):
                format_laads_bbox(30, 40, bad, 130)

    def test_download_rejects_truncated_content_length_and_size_mismatch(self):
        payload = HDF5_SIGNATURE + b"VALID_BODY"

        class _FakeResp:
            def __init__(self, body: bytes, headers: dict[str, str], max_chunk: int | None = None):
                self._buf = io.BytesIO(body)
                self.headers = headers
                self._max_chunk = max_chunk

            def read(self, n: int = -1) -> bytes:
                if self._max_chunk is not None and (n < 0 or n > self._max_chunk):
                    n = self._max_chunk
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = Path(tmp_dir) / "sample.h5"

            # 1) Truncated response (Content-Length says larger than received bytes) -> must fail
            with mock.patch(
                "packages.vnp46a3.client.urllib.request.urlopen",
                return_value=_FakeResp(payload, {"Content-Length": str(len(payload) + 10)}),
            ):
                with self.assertRaises(ValueError):
                    download_vnp46a3_file(
                        "https://example.test/sample.h5",
                        dest,
                        token="test-token",
                    )
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_suffix(".h5.part").exists())

            # 2) Expected metadata size mismatch -> must fail
            with mock.patch(
                "packages.vnp46a3.client.urllib.request.urlopen",
                return_value=_FakeResp(payload, {"Content-Length": str(len(payload))}),
            ):
                with self.assertRaises(ValueError):
                    download_vnp46a3_file(
                        "https://example.test/sample.h5",
                        dest,
                        token="test-token",
                        expected_size=len(payload) + 1,
                    )
            self.assertFalse(dest.exists())

            # 3) Matching Content-Length, expected_size, and POSIX cksum with small TCP chunks -> must pass
            ck = _PosixCksum()
            ck.update(payload)
            expected_cksum = ck.hexdigest()
            with mock.patch(
                "packages.vnp46a3.client.urllib.request.urlopen",
                return_value=_FakeResp(payload, {"Content-Length": str(len(payload))}, max_chunk=3),
            ):
                info = download_vnp46a3_file(
                    "https://example.test/sample.h5",
                    dest,
                    token="test-token",
                    expected_size=len(payload),
                    expected_checksum=expected_cksum,
                )
            self.assertTrue(dest.exists())
            self.assertEqual(dest.read_bytes(), payload)
            self.assertTrue(info["checksumVerified"])
            self.assertEqual(info["checksumAlgorithm"], "cksum")

            # 4) Wrong checksum (POSIX cksum and SHA-256) -> must fail and not overwrite dest
            dest2 = Path(tmp_dir) / "bad_cksum.h5"
            with mock.patch(
                "packages.vnp46a3.client.urllib.request.urlopen",
                return_value=_FakeResp(payload, {"Content-Length": str(len(payload))}),
            ):
                with self.assertRaises(ValueError):
                    download_vnp46a3_file(
                        "https://example.test/sample.h5",
                        dest2,
                        token="test-token",
                        expected_checksum="0",
                    )
            self.assertFalse(dest2.exists())

            good_sha256 = hashlib.sha256(payload).hexdigest()
            with mock.patch(
                "packages.vnp46a3.client.urllib.request.urlopen",
                return_value=_FakeResp(payload, {"Content-Length": str(len(payload))}),
            ):
                info_sha = download_vnp46a3_file(
                    "https://example.test/sample.h5",
                    dest2,
                    token="test-token",
                    expected_checksum=f"sha256:{good_sha256}",
                )
            self.assertTrue(dest2.exists())
            self.assertEqual(info_sha["checksumAlgorithm"], "sha256")
            self.assertTrue(info_sha["checksumVerified"])

    def test_tile_math_and_filename_parsing(self):
        self.assertEqual(
            tile_to_bounds("h30v05"),
            {"south": 30, "north": 40, "west": 120, "east": 130},
        )
        parsed = parse_vnp46_filename("VNP46A3.A2025001.h30v05.002.2026077004206.h5")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["product"], "VNP46A3")
        self.assertEqual(parsed["year"], 2025)
        self.assertEqual(parsed["dayOfYear"], 1)
        self.assertEqual(parsed["acquisitionDate"], "2025-01-01")
        self.assertEqual(parsed["tile"], "h30v05")
        self.assertEqual(parsed["bounds"], {"south": 30, "north": 40, "west": 120, "east": 130})

    def test_temporal_range_and_details_url(self):
        self.assertEqual(build_temporal_range(year=2025, month=2), "2025-02-01..2025-02-28")
        self.assertEqual(build_temporal_range(year=2024, month=2), "2024-02-01..2024-02-29")
        self.assertEqual(build_temporal_range(year=2025), "2025-01-01..2025-12-31")
        self.assertEqual(
            build_temporal_range(temporal_range="2025-01-01..2025-03-31"),
            "2025-01-01..2025-03-31",
        )
        self.assertEqual(
            format_laads_bbox(20, 50, 100, 150),
            "[BBOX]W100 N50 E150 S20",
        )
        url = build_details_url(
            product="VNP46A3",
            temporal_range="2025-01-01..2025-01-31",
            lat_min=20,
            lat_max=50,
            lon_min=100,
            lon_max=150,
            archive_set="5200",
            base_url="https://example.test",
        )
        self.assertIn("/api/v2/content/details?", url)
        self.assertIn("products=VNP46A3", url)
        self.assertIn("archiveSets=5200", url)
        self.assertIn("temporalRanges=2025-01-01..2025-01-31", url)
        self.assertIn("regions=%5BBBOX%5DW100%20N50%20E150%20S20", url)

    def test_search_pagination_and_strict_tile_filter(self):
        calls: list[tuple[str, dict[str, str]]] = []

        def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> dict:
            calls.append((url, headers))
            if len(calls) == 1:
                return {
                    "content": [
                        {
                            "name": "VNP46A3.A2025001.h30v05.002.2026077004206.h5",
                            "fileId": 1001,
                            "size": 123456,
                            "cksum": "abc123",
                            "downloadsLink": "/api/v2/content/archives/VNP46A3.A2025001.h30v05.002.2026077004206.h5",
                        },
                        # Adjacent tile outside East Asia bounds -> filtered out by strict_tile_filter
                        {
                            "name": "VNP46A3.A2025001.h27v05.002.2026077004206.h5",
                            "fileId": 1002,
                            "size": 123456,
                        },
                        # Non-h5 metadata file -> ignored
                        {
                            "name": "VNP46A3.A2025001.h30v05.002.2026077004206.h5.xml",
                            "fileId": 1003,
                        },
                    ],
                    "nextPageLink": "/api/v2/content/details?page=2",
                }
            return {
                "content": [
                    {
                        "name": "VNP46A3.A2025001.h31v05.002.2026077004206.h5",
                        "fileId": 1004,
                        "size": 234567,
                    }
                ]
            }

        res = search_vnp46a3_files(
            year=2025,
            month=1,
            region="east_asia",
            token="test-bearer-token",
            json_fetcher=fake_fetcher,
        )
        self.assertEqual(res["pagesFetched"], 2)
        self.assertEqual(res["totalGranules"], 2)
        names = [g["name"] for g in res["granules"]]
        self.assertEqual(
            names,
            [
                "VNP46A3.A2025001.h30v05.002.2026077004206.h5",
                "VNP46A3.A2025001.h31v05.002.2026077004206.h5",
            ],
        )
        self.assertEqual(calls[0][1]["Authorization"], "Bearer test-bearer-token")
        self.assertEqual(calls[0][1]["X-Requested-With"], "XMLHttpRequest")
        self.assertTrue(
            res["granules"][1]["downloadsLink"].endswith(
                "/api/v2/content/archives/VNP46A3.A2025001.h31v05.002.2026077004206.h5"
            )
        )

    def test_end_to_end_batch_upload_skip_and_dry_run(self):
        fake_s3, backend = _make_fake_backend()

        def fake_fetcher(url: str, headers: dict[str, str], timeout: int) -> dict:
            return {
                "content": [
                    {
                        "name": "VNP46A3.A2025001.h30v05.002.2026077004206.h5",
                        "fileId": 2001,
                        "size": 16,
                        "downloadsLink": "https://example.test/api/v2/content/archives/VNP46A3.A2025001.h30v05.002.2026077004206.h5",
                    }
                ]
            }

        download_calls: list[str] = []

        def fake_downloader(url: str, dest_path: Path, **kwargs) -> dict:
            download_calls.append(url)
            payload = HDF5_SIGNATURE + b"MOCKH5DATA"
            Path(dest_path).write_bytes(payload)
            return {"path": str(dest_path), "sizeBytes": len(payload), "downloadUrl": url}

        with tempfile.TemporaryDirectory() as tmp_dir:
            # 1) Dry-run: discovers file without downloading or writing to S3
            dry_res = run_vnp46a3_batch(
                year=2025,
                month=1,
                region="korea",
                dry_run=True,
                staging_dir=tmp_dir,
                backend=backend,
                json_fetcher=fake_fetcher,
                downloader=fake_downloader,
            )
            self.assertEqual(dry_res["ingest"]["plannedDryRun"], 1)
            self.assertEqual(dry_res["ingest"]["downloaded"], 0)
            self.assertEqual(len(download_calls), 0)
            self.assertEqual(len(fake_s3.objects), 0)

            # 2) First real run: downloads and uploads H5 + manifest to raw bucket
            first_res = run_vnp46a3_batch(
                year=2025,
                month=1,
                region="korea",
                token="fake-token",
                staging_dir=tmp_dir,
                backend=backend,
                json_fetcher=fake_fetcher,
                downloader=fake_downloader,
            )
            self.assertEqual(first_res["ingest"]["downloaded"], 1)
            self.assertEqual(first_res["ingest"]["skippedExisting"], 0)
            raw_key = "viirs/2025/VNP46A3.A2025001.h30v05.002.2026077004206.h5"
            self.assertIn(("starlight-raw", raw_key), fake_s3.objects)
            self.assertEqual(
                fake_s3.objects[("starlight-raw", raw_key)]["ContentType"],
                "application/x-hdf5",
            )
            manifest_key = first_res["ingest"]["manifestKey"]
            self.assertIn(("starlight-raw", manifest_key), fake_s3.objects)
            manifest = backend.get_json("raw", manifest_key)
            self.assertEqual(manifest["summary"]["downloaded"], 1)

            # 3) Second run with overwrite=False: idempotently skips already stored H5
            second_res = run_vnp46a3_batch(
                year=2025,
                month=1,
                region="korea",
                token="fake-token",
                overwrite=False,
                staging_dir=tmp_dir,
                backend=backend,
                json_fetcher=fake_fetcher,
                downloader=fake_downloader,
            )
            self.assertEqual(second_res["ingest"]["downloaded"], 0)
            self.assertEqual(second_res["ingest"]["skippedExisting"], 1)
            self.assertEqual(len(download_calls), 1)


if __name__ == "__main__":
    unittest.main()
