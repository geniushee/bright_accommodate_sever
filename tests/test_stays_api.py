"""
API tests for /api/stays (Viewport filtering, Bortle ascending order,
Naver Map landing URLs, and OpenAPI/Swagger schema verification).
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.stays import create_stays_router
from packages.storage import LocalStorageBackend


def _build_test_client(tmp_path, monkeypatch) -> TestClient:
    # Ensure JSON fallback path is exercised cleanly without needing a live Postgres server
    monkeypatch.setattr("app.routers.stays.is_app_db_configured", lambda: False)

    backend = LocalStorageBackend(data_root=tmp_path, url_prefix="/storage")
    backend.put_json(
        scope="public",
        key="stays/bortle5_stays_100.json",
        payload=[
            {
                "id": "2001",
                "title": "도심 호텔",
                "addr1": "서울특별시 중구",
                "lat": 37.5665,
                "lon": 126.9780,
                "lpValue": 15,
                "bortle": 9,
                "bortleName": "Bortle 9 (도심 중심부)",
                "regionTag": "서울특별시",
                "areacode": "1",
                "sigungucode": "24",
                "firstimage": "https://example.com/seoul.jpg",
            },
            {
                "id": "2002",
                "title": "영월 별빛 펜션",
                "addr1": "강원특별자치도 영월군",
                "lat": 37.1842,
                "lon": 128.4621,
                "lpValue": 3,
                "bortle": 3,
                "bortleName": "Bortle 3 (시골 밤하늘, 은하수 선명)",
                "regionTag": "별마로천문대권",
                "areacode": "32",
                "sigungucode": "8",
                "firstimage": "https://example.com/yeongwol.jpg",
            },
            {
                "id": "2003",
                "title": "영양 별하늘 산장",
                "addr1": "경상북도 영양군",
                "lat": 36.6579,
                "lon": 129.1126,
                "lpValue": 1,
                "bortle": 1,
                "bortleName": "Bortle 1 (완전 자연 칠흑)",
                "regionTag": "국제밤하늘보호공원권",
                "areacode": "35",
                "sigungucode": "14",
                "firstimage": "",
            },
        ],
    )

    test_app = FastAPI()
    test_app.include_router(create_stays_router(backend))
    return TestClient(test_app)


def test_list_stays_bortle_asc_and_naver_landing(tmp_path, monkeypatch):
    client = _build_test_client(tmp_path, monkeypatch)

    resp = client.get("/api/stays")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 3
    assert body["count"] == 3
    assert [it["id"] for it in body["items"]] == ["2003", "2002", "2001"]
    assert [it["bortle"] for it in body["items"]] == [1, 3, 9]

    first = body["items"][0]
    assert first["naverMapUrl"].startswith("https://map.naver.com/p/search/")
    assert first["naverMapAppUrl"].startswith("nmap://place?lat=36.657900&lng=129.112600")
    assert "rank" not in first


def test_list_stays_viewport_and_max_bortle_filter(tmp_path, monkeypatch):
    client = _build_test_client(tmp_path, monkeypatch)

    # Viewport covering Gangwon/Yeongwol only
    resp = client.get(
        "/api/stays",
        params={"south": 37.0, "north": 37.4, "west": 128.0, "east": 128.8},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == "2002"

    # Max bortle filter
    resp_b3 = client.get("/api/stays", params={"max_bortle": 3})
    assert resp_b3.status_code == 200
    assert [it["id"] for it in resp_b3.json()["items"]] == ["2003", "2002"]


def test_stay_detail_and_swagger_schema(tmp_path, monkeypatch):
    client = _build_test_client(tmp_path, monkeypatch)

    detail = client.get("/api/stays/2002")
    assert detail.status_code == 200
    item = detail.json()
    assert item["firstImage"] == "https://example.com/yeongwol.jpg"
    assert item["naverMapUrl"].startswith("https://map.naver.com/p/search/")

    # Verify OpenAPI/Swagger schema exposes StayItemResponse & Viewport params
    schema = client.get("/openapi.json").json()
    stays_get = schema["paths"]["/api/stays"]["get"]
    param_names = {p["name"] for p in stays_get["parameters"]}
    assert {"south", "north", "west", "east", "max_bortle", "sort"}.issubset(param_names)

    stay_props = schema["components"]["schemas"]["StayItemResponse"]["properties"]
    assert {"bortle", "lpValue", "lat", "lon", "naverMapUrl", "naverMapAppUrl", "firstImage"}.issubset(
        stay_props.keys()
    )
    assert "rank" not in stay_props
