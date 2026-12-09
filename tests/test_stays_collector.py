"""
Unit tests for stays collector over S3StorageBackend with RGB-based Bortle evaluation,
pure Bortle ascending ordering, nationwide collection, and Naver Map landing URL generation.
"""

from __future__ import annotations

import io
from PIL import Image

from packages.stays.collector import (
    collect_and_publish_stays,
    rgb_to_lp_level,
    _value_to_bortle,
)
from packages.stays.naver_map import build_naver_map_urls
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
    assert _value_to_bortle(rgb_to_lp_level((242, 242, 242)))[0] == 8
    assert _value_to_bortle(rgb_to_lp_level((255, 255, 255)))[0] == 9


def test_build_naver_map_urls():
    urls = build_naver_map_urls(
        title="별빛산장 펜션",
        lat=37.1842,
        lon=128.4621,
        addr1="강원특별자치도 영월군 무릉도원면",
        app_name="com.starlightstay",
    )
    assert urls["naverMapUrl"].startswith("https://map.naver.com/p/search/")
    assert "%EC%98%81%EC%9B%94%EA%B5%B0" in urls["naverMapUrl"]
    assert urls["naverMapAppUrl"].startswith("nmap://place?lat=37.184200&lng=128.462100&name=")
    assert "appname=com.starlightstay" in urls["naverMapAppUrl"]

    # When title already contains sigungu, do not duplicate sigungu prefix
    urls_no_dup = build_naver_map_urls(
        title="영월 별빛 캠핑장",
        lat=37.1842,
        lon=128.4621,
        addr1="강원특별자치도 영월군",
    )
    assert "%EC%98%81%EC%9B%94%EA%B5%B0" not in urls_no_dup["naverMapUrl"]

    # Direct place entry URL when naver_place_id is present
    urls_direct = build_naver_map_urls(
        title="별빛산장 펜션",
        lat=37.1842,
        lon=128.4621,
        naver_place_id="1234567890",
    )
    assert urls_direct["naverMapUrl"] == "https://map.naver.com/p/entry/place/1234567890"


def _make_synthetic_backend() -> tuple[S3StorageBackend, _FakeS3]:
    # Synthetic world PNG (360x140, ppd=1.0) with shuffled palette indices:
    # idx 0 = bright red (251, 90, 73 -> lp 11 -> Bortle 6)
    # idx 7 = dark blue (20, 47, 114 -> lp 3 -> Bortle 3)
    # idx 9 = pure black (0, 0, 0 -> lp 0 -> Bortle 1)
    img = Image.new("P", (360, 140), 0)
    palette = [251, 90, 73] * 256
    palette[7 * 3 : 7 * 3 + 3] = [20, 47, 114]
    palette[9 * 3 : 9 * 3 + 3] = [0, 0, 0]
    img.putpalette(palette)

    # Yeongwol (lat 37, lon 128) -> x=308, y=38 -> Bortle 3
    img.putpixel((308, 38), 7)
    # Yeongyang (lat 36, lon 129) -> x=309, y=39 -> Bortle 1
    img.putpixel((309, 39), 9)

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
    backend.put_bytes("raw", "lightpollution/world2025.png", buf.getvalue(), content_type="image/png")
    return backend, fake_s3


def test_collect_and_publish_stays_all_sorted_by_bortle_asc(monkeypatch):
    backend, fake_s3 = _make_synthetic_backend()

    def fake_fetch(_endpoint, _params):
        return [
            {
                "contentid": "1002",
                "title": "도심 호텔",
                "addr1": "강원특별자치도 춘천시",
                "mapy": "38.0",
                "mapx": "127.0",
                "firstimage": "https://example.com/city.jpg",
                "areacode": "32",
                "sigungucode": "13",
            },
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
                "contentid": "1003",
                "title": "영양 칠흑 산장",
                "addr1": "경상북도 영양군",
                "mapy": "36.0",
                "mapx": "129.0",
                "firstimage": "",  # No image, yet must still sort first due to Bortle 1!
                "areacode": "35",
                "sigungucode": "14",
            },
        ]

    monkeypatch.setenv("TOUR_API_BASE_URL", "https://example.test/KorService2")
    monkeypatch.setattr("packages.stays.collector._fetch_tour_json", fake_fetch)

    # Default: store ALL stays (max_bortle=9, target_limit=0) sorted purely by Bortle ASC
    res = collect_and_publish_stays(service_key="dummy-key", backend=backend, area_codes=[32, 35])
    assert res["backend"] == "s3"
    assert res["rasterKey"] == "lightpollution/world2025.png"
    assert res["count"] == 3
    assert res["maxBortle"] == 9
    assert res["outputUrl"] == "http://localhost:9000/starlight-public/stays/bortle5_stays_100.json"

    stored = fake_s3.objects[("starlight-public", "stays/bortle5_stays_100.json")]
    assert stored["CacheControl"] == CACHE_CONTROL_MUTABLE

    stays = backend.get_json("public", "stays/bortle5_stays_100.json")
    assert [s["id"] for s in stays] == ["1003", "1001", "1002"]
    assert [s["bortle"] for s in stays] == [1, 3, 6]
    assert "rank" not in stays[0]
    assert stays[0]["naverMapUrl"].startswith("https://map.naver.com/p/search/")
    assert stays[0]["naverMapAppUrl"].startswith("nmap://place?lat=36.000000&lng=129.000000")

    # With explicit max_bortle=5 filter
    res_b5 = collect_and_publish_stays(
        service_key="dummy-key",
        backend=backend,
        area_codes=[32, 35],
        max_bortle=5,
    )
    assert res_b5["count"] == 2
