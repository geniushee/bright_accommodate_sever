"""
Unit tests for stays collector over S3StorageBackend with RGB-based Bortle classification.
"""

from __future__ import annotations

import io
from PIL import Image

from packages.stays.collector import (
    collect_and_publish_stays,
    rgb_to_lp_level,
    _value_to_bortle,
)
from packages.storage import CACHE_CONTROL_MUTABLE, S3StorageBackend, StorageConfig


class _FakeErr(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}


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
            raise _FakeErr()
        return {}

    def delete_object(self, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)


def test_rgb_to_bortle_mapping():
    assert rgb_to_lp_level((0, 0, 0)) == 0
    assert _value_to_bortle(rgb_to_lp_level((0, 0, 0)))[0] == 1
    assert rgb_to_lp_level((20, 47, 114)) == 3
    assert _value_to_bortle(rgb_to_lp_level((20, 47, 114)))[0] == 3
    assert rgb_to_lp_level((251, 90, 73)) == 11
    assert _value_to_bortle(rgb_to_lp_level((251, 90, 73)))[0] == 6


def test_collect_and_publish_stays_with_world_raster_in_s3(monkeypatch):
    # Synthetic world PNG (360x140, ppd=1.0) with shuffled palette indices:
    # idx 0 = bright red (251, 90, 73 -> Bortle 6, filtered out)
    # idx 7 = dark blue (20, 47, 114 -> Bortle 3, included!)
    img = Image.new("P", (360, 140), 0)
    palette = [251, 90, 73] * 256
    palette[7 * 3 : 7 * 3 + 3] = [20, 47, 114]
    img.putpalette(palette)

    # Yeongwol (~lat 37, lon 128) -> x = 128 - (-180) = 308, y = 75 - 37 = 38
    img.putpixel((308, 38), 7)

    buf = io.BytesIO()
    img.save(buf, format="PNG")

    fake_s3 = _FakeS3()
    cfg = StorageConfig(
        backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_raw_bucket="starlight-raw",
        s3_public_bucket="starlight-public",
        s3_public_base_url="http://localhost:9000/starlight-public",
    )
    backend = S3StorageBackend(cfg, client=fake_s3)
    backend.put_bytes("raw", "light_pollution/world2025.png", buf.getvalue(), content_type="image/png")

    def fake_fetch(_endpoint, _params):
        return [
            {
                "contentid": "1001",
                "title": "영월 별빛 캠핑장",
                "addr1": "강원특별자치도 영월군",
                "mapy": "37.0",
                "mapx": "128.0",
                "firstimage": "https://example.com/img.jpg",
                "areacode": "32",
                "sigungucode": "8",
            },
            {
                "contentid": "1002",
                "title": "도심 호텔",
                "addr1": "강원특별자치도 춘천시",
                "mapy": "38.0",
                "mapx": "127.0",
                "areacode": "32",
                "sigungucode": "13",
            },
        ]

    monkeypatch.setenv("TOUR_API_BASE_URL", "https://apis.data.go.kr/B551011/KorService2")
    monkeypatch.setattr("packages.stays.collector._fetch_tour_json", fake_fetch)

    res = collect_and_publish_stays(service_key="dummy-key", backend=backend)
    assert res["backend"] == "s3"
    assert res["rasterKey"] == "light_pollution/world2025.png"
    assert res["count"] == 1
    assert res["outputUrl"] == "http://localhost:9000/starlight-public/stays/bortle5_stays_100.json"

    stored = fake_s3.objects[("starlight-public", "stays/bortle5_stays_100.json")]
    assert stored["CacheControl"] == CACHE_CONTROL_MUTABLE
    stays = backend.get_json("public", "stays/bortle5_stays_100.json")
    assert len(stays) == 1
    assert stays[0]["id"] == "1001"
    assert stays[0]["bortle"] == 3
    assert stays[0]["regionTag"] == "별마로천문대권"
