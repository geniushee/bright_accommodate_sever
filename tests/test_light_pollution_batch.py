"""
Unit tests for World Light Pollution Atlas crawler, RGB-based tile splitter,
and manual batch orchestrator (with in-memory fake S3 backend).
"""

from __future__ import annotations

import io
import zipfile
from PIL import Image
import pytest

from packages.light_pollution.crawler import (
    find_world_map_url_in_html,
    inspect_png_header,
    is_borderless_fullres_world_filename,
)
from packages.light_pollution.processor import generate_world_viirs_tiles
from packages.light_pollution.batch import run_world_light_pollution_batch
from packages.storage import (
    CACHE_CONTROL_IMMUTABLE,
    CACHE_CONTROL_MUTABLE,
    S3StorageBackend,
    StorageConfig,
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


def test_borderless_fullres_filename_matching():
    assert is_borderless_fullres_world_filename("world2025.png", 2025) is True
    assert is_borderless_fullres_world_filename("/lp2025/world2025.zip", 2025) is True
    # Bordered & reduced-res variants MUST be rejected
    assert is_borderless_fullres_world_filename("world2025B.png", 2025) is False
    assert is_borderless_fullres_world_filename("world2025_low25.png", 2025) is False
    assert is_borderless_fullres_world_filename("world2025_med.png", 2025) is False
    assert is_borderless_fullres_world_filename("asia2025.png", 2025) is False


def test_find_world_map_url_in_html_prefers_borderless_png():
    html = """
    <html><body>
      <a href="../lp2025/world2025_low25.png">Medium res</a>
      <a href="../lp2025/world2025B.png">Full res with borders</a>
      <a href="../lp2025/world2025.png">Full res borderless</a>
    </body></html>
    """
    url = find_world_map_url_in_html(html, "https://example.test/astronomy/lp/", 2025)
    assert url == "https://example.test/astronomy/lp2025/world2025.png"


def test_generate_world_tiles_and_batch_with_fake_s3(tmp_path):
    # Create a tiny synthetic indexed world PNG: 360x140 (ppd=1.0)
    # Palette index 0 = black (ocean/dark -> alpha 0), index 5 = bright yellow (184, 166, 37)
    img = Image.new("P", (360, 140), 0)
    palette = [0, 0, 0] * 256
    palette[5 * 3 : 5 * 3 + 3] = [184, 166, 37]
    img.putpalette(palette)

    # Paint a bright light-pollution patch over Korea (~lat 35..40, lon 125..130)
    # x = lon - (-180) = 305..310, y = 75 - lat = 35..40
    for y in range(35, 40):
        for x in range(305, 310):
            img.putpixel((x, y), 5)

    local_png = tmp_path / "world2025.png"
    img.save(local_png, format="PNG")
    info = inspect_png_header(local_png.read_bytes())
    assert info["width"] == 360 and info["height"] == 140

    fake_s3 = _FakeS3()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    backend = S3StorageBackend(cfg, client=fake_s3)

    result = run_world_light_pollution_batch(
        year=2025,
        local_file=local_png,
        require_full_res=False,
        lat_min=25,
        lat_max=45,
        lon_min=110,
        lon_max=140,
        backend=backend,
    )

    assert ("starlight-raw", "lightpollution/world2025.png") in fake_s3.objects
    assert result["tiles"]["generatedTiles"] == 1
    assert result["tiles"]["skippedEmptyTiles"] == 5

    tile_obj = fake_s3.objects[("starlight-public", "lightpollution/2025_tile_35_120.png")]
    assert tile_obj["ContentType"] == "image/png"
    assert tile_obj["CacheControl"] == CACHE_CONTROL_IMMUTABLE

    manifest_obj = fake_s3.objects[("starlight-public", "lightpollution/tiles_manifest.json")]
    assert manifest_obj["CacheControl"] == CACHE_CONTROL_MUTABLE

    manifest = backend.get_json("public", "lightpollution/tiles_manifest.json")
    assert manifest["tiles"]["35_120"]["hasData"] is True
    assert manifest["tiles"]["35_120"]["file"] == "2025_tile_35_120.png"
    assert manifest["tiles"]["35_120"]["url"] == "http://localhost:9000/starlight-public/lightpollution/2025_tile_35_120.png"
    assert manifest["tiles"]["25_110"]["hasData"] is False
