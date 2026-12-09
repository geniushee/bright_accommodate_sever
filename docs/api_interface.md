# Starlight Stay API 인터페이스 명세서

프론트엔드 개발 및 연동을 위한 `bright_accommodate_sever` (FastAPI)의 **현재 구현 완료된 전체 API 명세**입니다.  
기준 코드: `app/main.py`, `app/routers/assets.py`, `app/routers/stays.py`, `app/routers/observations.py`, `app/cache.py`

---

## 1. 공통 규칙

- **Base URL (로컬 개발)**: `http://localhost:8000` (환경변수 `FASTAPI_PORT`로 변경 가능)
- **Interactive Docs (Swagger / OpenAPI)**: `http://localhost:8000/docs`, `http://localhost:8000/openapi.json`
- **CORS**: `.env`의 `CORS_ORIGINS` 설정 적용 (미설정 시 `*`)
- **시간 표기**: 모든 타임스탬프는 **UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`)** 형식
- **이미지 로딩 방식**:
  - API는 메타데이터·통계·**이미지 공개 URL(`url`)**만 JSON으로 반환합니다.
  - 실제 PNG 타일 이미지는 FastAPI를 거치지 않고 `url` (MinIO / Cloudflare R2 + CDN)에서 브라우저가 직접 병렬 로딩합니다 (`Cache-Control: public, max-age=31536000, immutable`).
- **응답 캐시 헤더**:
  - `X-Cache`: `MISS` (DB 조회 후 캐시 저장) 또는 `HIT` (서버 메모리 TTL 캐시 응답)
  - `Cache-Control`: 레이어별 브라우저/CDN 권장 TTL 포함
- **에러 응답 형식 (FastAPI 표준)**:
  ```json
  { "detail": "Active light pollution dataset not found." }
  ```

---

## 2. 엔드포인트 요약

| 구분 | Method | Path | 설명 | 서버 캐시 TTL |
| :--- | :---: | :--- | :--- | :---: |
| **시스템** | `GET` | `/health` | 서버·DB·스토리지·캐시 상태 확인 | 없음 |
| **이미지 자산 (권장)** | `GET` | `/api/assets/light-pollution/tiles` | 광공해 타일 목록 (Viewport + Bortle 필터) | 1시간 |
| **이미지 자산 (권장)** | `GET` | `/api/assets/viirs/latest` | NASA VIIRS 월간 타일 목록 (Viewport + 기간) | 1시간 |
| **이미지 자산 (권장)** | `GET` | `/api/assets/satellite/latest` | 최신 천리안 2A호(GK2A) 구름 타일 | 30초 |
| **이미지 자산 (권장)** | `GET` | `/api/assets/satellite/frames` | 시간 구간별 구름 타일 타임랩스 | 과거 10분 / 최신 30초 |
| **캐시 관리** | `POST` | `/api/assets/cache/invalidate` | 레이어별 서버 메모리 캐시 무효화 | - |
| **숙소 (RDB)** | `GET` | `/api/stays` | 숙소 목록·평가연도·Bortle·별점수 필터 조회 | 없음 |
| **숙소 (RDB)** | `POST` | `/api/stays` | 숙소 등록 / UPSERT (평가연도·점수 포함) | 없음 |
| **숙소 (RDB)** | `GET` | `/api/stays/nearby` | 좌표 기준 인근 청정(Bortle ≤ N) 숙소 검색 | 없음 |
| **숙소 (RDB)** | `GET` | `/api/stays/{stay_id}` | 숙소 단건 상세 + 리뷰 요약 조회 | 없음 |
| **숙소 리뷰** | `GET` | `/api/stays/{stay_id}/reviews` | 숙소별 리뷰 목록 조회 | 없음 |
| **숙소 리뷰** | `POST` | `/api/stays/{stay_id}/reviews` | 숙소 리뷰 작성 (방문 시각 구름량 자동 스냅샷) | 없음 |
| **숙소 리뷰** | `DELETE` | `/api/stays/{stay_id}/reviews/{review_id}` | 숙소 리뷰 삭제 | 없음 |
| **관측지 블로그** | `GET` | `/api/observations` | 관측지 블로그 목록 (태그·기간·Viewport 필터) | 없음 |
| **관측지 블로그** | `POST` | `/api/observations` | 관측지 글 작성 (관측 구간 구름 타임랩스 자동 매칭) | 없음 |
| **관측지 블로그** | `GET` | `/api/observations/{log_id}` | 관측지 상세 (본문·업로드 사진·구름 타임랩스) | 없음 |
| **관측지 블로그** | `PATCH` | `/api/observations/{log_id}` | 관측지 글 수정 (구간 변경 시 구름 재매칭) | 없음 |
| **관측지 블로그** | `DELETE` | `/api/observations/{log_id}` | 관측지 글 삭제 | 없음 |
| **관측지 미디어** | `POST` | `/api/observations/{log_id}/media` | 관측 사진 업로드 (`multipart/form-data`) | 없음 |
| **관측지 미디어** | `DELETE` | `/api/observations/{log_id}/media/{media_id}` | 관측 사진 삭제 | 없음 |
| **관측지 구름** | `POST` | `/api/observations/{log_id}/clouds/sync` | 관측 시간 범위(`start~end`) 구름 타일 수동 재매칭 | 없음 |
| **레거시 (하위호환)** | `GET` | `/api/layers/config` | 기존 레이어 매니페스트 URL 설정 | 없음 |
| **레거시 (하위호환)** | `GET` | `/api/satellite/meta` | 운영 `cloud/latest_meta.json` 원본 | 없음 |
| **레거시 (하위호환)** | `GET` | `/api/test/satellite/meta` | 테스트 `test/cloud/latest_meta.json` 원본 | 없음 |
| **레거시 (하위호환)** | `GET` | `/api/satellite/manifests/{date_str}` | 일별 위성 매니페스트 원본 | 없음 |

---

## 3. 시스템 API

### `GET /health`
서버, PostgreSQL(`starlight` DB), 오브젝트 스토리지, TTL 캐시 상태를 확인합니다.

**Response `200 OK`**
```json
{
  "status": "ok",
  "dbStatus": "ok",
  "cacheStats": {
    "entries": 2,
    "hits": 14,
    "misses": 3
  },
  "storageBackend": "s3",
  "publicBaseUrl": "http://localhost:9000/starlight-public",
  "storagePath": "/data/public",
  "storageExists": false
}
```

---

## 4. RDB 기반 지도 이미지 자산 API (프론트엔드 권장)

모든 공간 조회(`south`, `north`, `west`, `east`)는 **현재 지도 Viewport와 겹치는 타일**만 반환합니다 (`tile.north >= south AND tile.south <= north AND tile.east >= west AND tile.west <= east`). 좌표 파라미터를 생략하면 전체 타일을 반환합니다.

### 4-1. `GET /api/assets/light-pollution/tiles`
광공해 10°×10° Web Mercator RGBA 타일 및 Bortle 통계를 조회합니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `south` | float | N | - | Viewport 남단 위도 (`-90..90`) |
| `north` | float | N | - | Viewport 북단 위도 (`-90..90`) |
| `west` | float | N | - | Viewport 서단 경도 (`-180..180`) |
| `east` | float | N | - | Viewport 동단 경도 (`-180..180`) |
| `max_bortle` | int | N | - | 최소 Bortle 등급 상한 필터 (`1..9`, 예: `4` → `min_bortle <= 4`) |
| `dark_category` | string | N | - | 청정 등급 필터 (`EXCELLENT` \| `GOOD` \| `MODERATE` \| `URBAN`) |
| `year` | int | N | 활성 연도 | 특정 기준 연도 조회 (예: `2025`) |
| `namespace` | string | N | `production` | 데이터셋 네임스페이스 |
| `include_empty` | bool | N | `false` | 데이터 없는 빈 타일(`hasData=false`) 포함 여부 |

**Response Headers**: `Cache-Control: public, max-age=300`, `X-Cache: HIT | MISS`

**Response `200 OK`**
```json
{
  "dataset": {
    "id": 3,
    "layerType": "LIGHT_POLLUTION",
    "namespace": "production",
    "referenceYear": 2025,
    "sourceName": "djlorenz_atlas",
    "ppd": 120.0,
    "tileSizeDeg": 10,
    "isActive": true
  },
  "count": 2,
  "tiles": [
    {
      "id": 101,
      "assetKey": "30_120",
      "hasData": true,
      "objectKey": "lightpollution/2025_tile_30_120.png",
      "url": "http://localhost:9000/starlight-public/lightpollution/2025_tile_30_120.png",
      "bounds": { "south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0 },
      "width": 1200,
      "height": 1466,
      "sizeBytes": 184320,
      "metrics": {
        "tileKey": "30_120",
        "gridLat": 30,
        "gridLon": 120,
        "minBortle": 1,
        "maxBortle": 9,
        "avgBortle": 3.24,
        "darkSkyRatio": 0.7215,
        "darkCategory": "GOOD",
        "bortleHistogram": { "1": 0.32, "2": 0.15, "3": 0.14, "4": 0.11, "5": 0.10 }
      }
    }
  ]
}
```
> **참고**: 아직 `light_pollution_dag` 배치가 실행되지 않아 활성 데이터셋이 없는 경우 `404 Not Found`를 반환합니다.

---

### 4-2. `GET /api/assets/viirs/latest`
NASA Black Marble VIIRS(VNP46A3 월간 / VNP46A4 연간) 야간 조도 타일 오버레이를 조회합니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `south`, `north`, `west`, `east` | float | N | - | Viewport BBox 필터 |
| `period` | string | N | 활성 최신 기간 | 특정 월 지정 (예: `2025-10`, `2025-11`) |
| `namespace` | string | N | `production` | 데이터셋 네임스페이스 |
| `include_empty` | bool | N | `false` | 빈 타일 포함 여부 |

**Response Headers**: `Cache-Control: public, max-age=300`, `X-Cache: HIT | MISS`

**Response `200 OK`**
```json
{
  "dataset": {
    "id": 2,
    "layerType": "NASA_VIIRS",
    "namespace": "production",
    "referenceYear": 2025,
    "period": "2025-11",
    "sourceName": "nasa_black_marble_vnp46a3",
    "tileSizeDeg": 10,
    "isActive": true
  },
  "count": 9,
  "tiles": [
    {
      "id": 22,
      "assetKey": "2025-11_30_120",
      "hasData": true,
      "objectKey": "nasa/vnp46a3/2025-11/tile_30_120.png",
      "url": "http://localhost:9000/starlight-public/nasa/vnp46a3/2025-11/tile_30_120.png",
      "bounds": { "south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0 },
      "width": 2400,
      "height": 2931,
      "sizeBytes": 1456128,
      "observedAt": "2025-11-01T00:00:00Z",
      "metrics": {
        "productCode": "VNP46A3",
        "granuleId": "VNP46A3.A2025305.h30v05.002.2025342123456.h5",
        "compositeType": "NearNadir_Composite_Snow_Free",
        "meanRadiance": 4.812,
        "p95Radiance": 22.45,
        "glowPixelRatio": 0.1842
      }
    }
  ]
}
```
> 참고: 기존 백필 데이터는 `meanRadiance`/`p95Radiance`/`glowPixelRatio`가 `null`일 수 있으며, 신규 배치 실행분부터 자동 계산되어 채워집니다.

---

### 4-3. `GET /api/assets/satellite/latest`
가장 최근 관측 시각의 천리안 2A호(GK2A) 구름 오버레이 타일과 구름량 요약을 반환합니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `area` | string | N | `ea` | 위성 영역 코드 (`ea` 동아시아 / `ko` 한반도) |
| `south`, `north`, `west`, `east` | float | N | - | Viewport BBox 필터 |
| `namespace` | string | N | `production` | `production` \| `test` |

**Response Headers**: `Cache-Control: public, max-age=30`, `X-Cache: HIT | MISS`

**Response `200 OK`**
```json
{
  "observedAt": "2026-12-06T05:00:00Z",
  "area": "ea",
  "namespace": "production",
  "cloudCoveragePct": 39.15,
  "clearSkyRatio": 0.6085,
  "tileCount": 9,
  "tiles": [
    {
      "id": 1295,
      "assetKey": "20261206_0500_30_120",
      "objectKey": "cloud/20261206/0500_tile_30_120.png",
      "url": "http://localhost:9000/starlight-public/cloud/20261206/0500_tile_30_120.png",
      "bounds": { "south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0 },
      "width": 512,
      "height": 625,
      "sizeBytes": 64512,
      "metrics": {
        "satelliteName": "GK2A",
        "channel": "IR105",
        "areaCode": "ea",
        "cloudCoveragePct": 31.4,
        "clearSkyRatio": 0.686
      }
    }
  ]
}
```

---

### 4-4. `GET /api/assets/satellite/frames`
시간 범위(`from` ~ `to`) 내 위성 구름 프레임을 **관측 시각 오름차순**으로 반환합니다. 구름 타임랩스 재생 및 관측 시간대별 구름량 확인에 사용합니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `from` | string | N | - | 시작 시각 (UTC ISO-8601, 예: `2026-12-06T00:00:00Z`) |
| `to` | string | N | - | 종료 시각 (UTC ISO-8601, 예: `2026-12-06T06:00:00Z`) |
| `area` | string | N | `ea` | 위성 영역 코드 |
| `max_cloud_pct` | float | N | - | 구름량 상한 필터 (`0..100`, 예: `30` → 30% 이하 타일/프레임만) |
| `south`, `north`, `west`, `east` | float | N | - | Viewport BBox 필터 |
| `namespace` | string | N | `production` | `production` \| `test` |
| `limit` | int | N | `48` | 최대 프레임(타임슬롯) 수 (`1..288`, 최신순 `limit`개 추출 후 오름차순 정렬) |

**Response Headers**:
- `to`가 현재 시각보다 15분 이상 과거이면 `Cache-Control: public, max-age=600` (서버 TTL 10분)
- 그 외 `Cache-Control: public, max-age=30` (서버 TTL 30초)

**Response `200 OK`**
```json
{
  "area": "ea",
  "namespace": "production",
  "from": "2026-12-06T04:30:00Z",
  "to": "2026-12-06T05:00:00Z",
  "frameCount": 3,
  "frames": [
    {
      "observedAt": "2026-12-06T04:40:00Z",
      "area": "ea",
      "cloudCoveragePct": 41.2,
      "clearSkyRatio": 0.588,
      "tileCount": 9,
      "tiles": [
        {
          "id": 1265,
          "assetKey": "20261206_0440_30_120",
          "objectKey": "cloud/20261206/0440_tile_30_120.png",
          "url": "http://localhost:9000/starlight-public/cloud/20261206/0440_tile_30_120.png",
          "bounds": { "south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0 },
          "width": 512,
          "height": 625,
          "cloudCoveragePct": 34.0,
          "clearSkyRatio": 0.66
        }
      ]
    }
  ]
}
```

---

### 4-5. `POST /api/assets/cache/invalidate`
배치 갱신 직후 등 필요 시 서버 메모리 TTL 캐시를 수동 무효화합니다.

**Query Parameters**: `prefix` (`all` \| `lp` \| `viirs` \| `satellite`, 기본값 `all`)

**Response `200 OK`**
```json
{
  "prefix": "viirs",
  "cleared": 1,
  "stats": { "entries": 2, "hits": 14, "misses": 4 }
}
```

---

## 5. 숙소 & 숙소 리뷰 API (RDB 기반)

`stays` 테이블은 지도 이미지 도메인(`image_datasets`, `map_image_assets`)과 완전 독립적이며, 평가 기준 연도(`lpEvalYear`)·광공해 등급(`lpValue`, `bortle`)·종합 별관측 점수(`skyScore`, 0~100)를 자체 컬럼으로 보관합니다.

### 5-1. `GET /api/stays`
지도 Viewport(`south`, `north`, `west`, `east`), 최대 Bortle 등급, 평가 연도, 시도 코드, 검색어로 숙소 목록을 조회합니다.  
기본 정렬은 **Bortle 오름차순(`bortle ASC, lp_value ASC, id ASC`)**이며, 각 숙소에 네이버 지도 웹 랜딩 URL(`naverMapUrl`)과 모바일 앱 딥링크(`naverMapAppUrl`)가 포함됩니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `south`, `north`, `west`, `east` | float | N | - | 지도 Viewport BBox 필터 (`lat`, `lon` 범위) |
| `max_bortle` | int | N | - | 최대 Bortle 등급 상한 (`1..9`) |
| `eval_year` | int | N | - | 광공해 평가 기준 연도 |
| `min_sky_score` | float | N | - | 최소 별관측 점수 (`0..100`) |
| `region_tag` | string | N | - | 권역 태그 필터 |
| `area_code` | string | N | - | TourAPI 시도 코드 (예: `32`) |
| `q` | string | N | - | 숙소명 또는 주소 검색어 |
| `sort` | string | N | `bortle_asc` | `bortle_asc` (기본: Bortle/lpValue 오름차순) \| `sky_score_desc` |
| `limit` | int | N | `50` | 반환 개수 (`1..200`) |
| `offset` | int | N | `0` | 페이징 오프셋 |

**Response `200 OK`**
```json
{
  "total": 1240,
  "count": 1,
  "items": [
    {
      "id": 1,
      "externalContentId": "2754321",
      "title": "별빛산장 펜션",
      "addr1": "강원특별자치도 영월군 ...",
      "addr2": null,
      "tel": "033-374-0000",
      "firstImage": "http://tong.visitkorea.or.kr/cms/resource/...",
      "areaCode": "32",
      "sigunguCode": "8",
      "lat": 37.1842,
      "lon": 128.4621,
      "regionTag": "별마로천문대권",
      "lpEvalYear": 2025,
      "lpValue": 3,
      "bortle": 3,
      "bortleName": "Bortle 3 (시골 밤하늘, 은하수 선명)",
      "skyScore": 80.0,
      "naverPlaceId": null,
      "naverMapUrl": "https://map.naver.com/p/search/%EC%98%81%EC%9B%94%EA%B5%B0%20%EB%B3%84%EB%B9%9B%EC%82%B0%EC%9E%A5%20%ED%8E%9C%EC%85%98",
      "naverMapAppUrl": "nmap://place?lat=37.184200&lng=128.462100&name=%EB%B3%84%EB%B9%9B%EC%82%B0%EC%9E%A5%20%ED%8E%9C%EC%85%98&appname=com.starlightstay",
      "evaluatedAt": "2026-12-06T07:00:00Z",
      "updatedAt": "2026-12-06T07:00:00Z",
      "reviewSummary": {
        "count": 2,
        "avgRating": 4.5,
        "avgSkyClarity": 5.0
      }
    }
  ]
}
```

### 5-2. `POST /api/stays`
숙소를 등록하거나 `externalContentId` 기준으로 UPSERT합니다 (`skyScore` 생략 시 `lpValue`/`bortle`로 자동 계산).

**Request Body (`application/json`)**
```json
{
  "externalContentId": "2754321",
  "title": "별빛산장 펜션",
  "addr1": "강원특별자치도 영월군 ...",
  "lat": 37.1842,
  "lon": 128.4621,
  "regionTag": "별마로천문대권",
  "lpEvalYear": 2025,
  "lpValue": 3,
  "bortle": 3
}
```

### 5-3. `GET /api/stays/nearby`
중심 좌표`(lat, lon)` 기준 가까운 Bortle ≤ `max_bortle` 청정 숙소 목록을 거리순으로 반환합니다 (RDB 우선 조회, 비어 있을 경우 기존 JSON 폴백).

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `lat` | float | **Y** | - | 중심 위도 |
| `lon` | float | **Y** | - | 중심 경도 |
| `limit` | int | N | `10` | 반환 개수 (`1..50`) |
| `max_bortle` | int | N | `5` | 최대 Bortle 등급 (`1..9`) |
| `eval_year` | int | N | - | 평가 기준 연도 필터 |
| `min_sky_score` | float | N | - | 최소 별관측 점수 필터 (`0..100`) |

**Response `200 OK`**
```json
[
  {
    "id": 1,
    "externalContentId": "2754321",
    "title": "별빛산장 펜션",
    "addr1": "강원특별자치도 영월군 ...",
    "lat": 37.1842,
    "lon": 128.4621,
    "regionTag": "별마로천문대권",
    "lpEvalYear": 2025,
    "lpValue": 3,
    "bortle": 3,
    "skyScore": 80.0,
    "evaluatedAt": "2026-12-06T07:00:00Z",
    "updatedAt": "2026-12-06T07:00:00Z",
    "distanceKm": 4.2,
    "reviewSummary": {
      "count": 2,
      "avgRating": 4.5,
      "avgSkyClarity": 5.0
    }
  }
]
```

### 5-4. `GET /api/stays/{stay_id}`
내부 DB `id` 또는 `externalContentId`로 숙소 상세 및 `reviewSummary`를 조회합니다.

### 5-5. `GET /api/stays/{stay_id}/reviews` · `POST /api/stays/{stay_id}/reviews` · `DELETE /api/stays/{stay_id}/reviews/{review_id}`
- `POST` 시 `visitedAt`을 전달하고 `cloudCoveragePctSnapshot`을 생략하면, 해당 시각(±30분)에 숙소 좌표를 포함하는 가장 가까운 `SATELLITE_CLOUD` 타일의 구름량을 자동 스냅샷합니다.

**`POST /api/stays/{stay_id}/reviews` Request Body**
```json
{
  "rating": 5,
  "skyClarityScore": 5,
  "visitedAt": "2026-12-06T05:00:00Z",
  "content": "은하수가 육안으로도 또렷하게 보였습니다."
}
```

---

## 6. 관측지 블로그 & 구름 범위 매칭 API (`observation_logs`)

관측지는 **숙소를 연결(`stayId`)**하거나 **임의의 좌표(`locationName`, `lat`, `lon`)**를 지정할 수 있으며, `observedStartAt ~ observedEndAt` 범위의 위성 구름 타일을 자동으로 매칭해 타임랩스 리스트(`cloudAssets`)와 구름 통계(`avgCloudCoveragePct`, `minCloudCoveragePct`)를 제공합니다.

### 6-1. `POST /api/observations`
관측지 블로그 글을 생성합니다 (`stayId`만 전달하고 `locationName`/`lat`/`lon`/`bortleSnapshot`을 생략하면 숙소 정보를 자동 복사).

**Request Body (`application/json`)**
```json
{
  "stayId": 1,
  "title": "영월 별마로 은하수 관측기",
  "content": "## 관측 후기\n구름이 걷히면서 은하수가 선명하게 올라왔습니다.",
  "tags": ["milkyway", "yeongwol"],
  "equipmentInfo": "Sony A7M4 + 24mm f/1.4",
  "status": "PUBLISHED",
  "observedStartAt": "2026-12-06T03:00:00Z",
  "observedEndAt": "2026-12-06T05:00:00Z",
  "skyClarityScore": 5,
  "autoLinkClouds": true
}
```

### 6-2. `GET /api/observations`
관측지 블로그 목록을 조회합니다.

**Query Parameters**: `status` (`PUBLISHED` | `DRAFT` | `ALL`, 기본 `PUBLISHED`), `stay_id`, `tag`, `from`, `to` (관측 구간 겹침 검색), `south`/`north`/`west`/`east` (Viewport), `limit` (`1..100`, 기본 `20`), `offset` (기본 `0`)

### 6-3. `GET /api/observations/{log_id}`
관측지 블로그 상세(본문 `content`, 연결 숙소 `stay`, 정렬된 업로드 이미지 `media[]`, 시간순 구름 타일 `cloudAssets[]`)를 반환합니다.

### 6-4. `PATCH /api/observations/{log_id}` · `DELETE /api/observations/{log_id}`
- `PATCH` 시 `observedStartAt`/`observedEndAt`/`lat`/`lon`이 변경되고 `autoSyncClouds=true`(기본값)이면 구름 타일 매칭이 자동 갱신됩니다.

### 6-5. `POST /api/observations/{log_id}/media` · `DELETE /api/observations/{log_id}/media/{media_id}`
관측 사진을 `multipart/form-data`로 업로드합니다 (`image/jpeg`, `image/png`, `image/webp`, `image/gif`, 최대 15MB).
- **Form Fields**: `file` (필수), `caption` (선택), `sort_order` (기본 `0`), `is_cover` (기본 `false`, `true` 시 기존 대표 이미지 해제), `taken_at` (선택, ISO-8601)
- 업로드는 공개 버킷(`observations/{log_id}/{uuid}.{ext}`)에 저장되며 응답에 즉시 렌더링 가능한 `url`, `width`, `height`, `sizeBytes`가 포함됩니다.

### 6-6. `POST /api/observations/{log_id}/clouds/sync`
관측 시간 범위(`observedStartAt ~ observedEndAt`)의 위성 구름 타일 매칭을 수동 재실행합니다 (`?area=ea` 선택).

---

## 7. 하위 호환(Legacy) API

기존 프론트엔드 호환을 위해 유지 중인 엔드포인트입니다. 신규 화면은 **4절 `/api/assets/*`** 사용을 권장합니다.

| Method | Path | 설명 |
| :---: | :--- | :--- |
| `GET` | `/api/layers/config` | 광공해 매니페스트 URL, NASA 단일 이미지 URL, 위성 `latest_meta.json` URL 반환 |
| `GET` | `/api/satellite/meta` | `public/cloud/latest_meta.json` 원본 JSON 반환 |
| `GET` | `/api/test/satellite/meta` | `public/test/cloud/latest_meta.json` 원본 JSON 반환 |
| `GET` | `/api/satellite/manifests/{date_str}?test=false` | `YYYY-MM-DD` / `YYYYMMDD` 일별 매니페스트 원본 JSON 반환 |

---

## 8. 프론트엔드 TypeScript 타입 정의 (복사 사용)

```ts
export interface GeoBounds {
  south: number;
  north: number;
  west: number;
  east: number;
}

export interface DatasetInfo {
  id: number;
  layerType: "LIGHT_POLLUTION" | "NASA_VIIRS" | "SATELLITE_CLOUD";
  namespace: string;
  referenceYear: number | null;
  period?: string | null;
  sourceName: string;
  ppd?: number | null;
  tileSizeDeg: number | null;
  isActive: boolean;
}

export interface LpTileMetrics {
  tileKey: string;
  gridLat: number;
  gridLon: number;
  minBortle: number | null;
  maxBortle: number | null;
  avgBortle: number | null;
  darkSkyRatio: number | null;
  darkCategory: "EXCELLENT" | "GOOD" | "MODERATE" | "URBAN" | null;
  bortleHistogram: Record<string, number> | null;
}

export interface LpTileAsset {
  id: number;
  assetKey: string;
  hasData: boolean;
  objectKey: string | null;
  url: string | null;
  bounds: GeoBounds;
  width: number | null;
  height: number | null;
  sizeBytes: number | null;
  metrics: LpTileMetrics | null;
}

export interface LpTilesResponse {
  dataset: DatasetInfo;
  count: number;
  tiles: LpTileAsset[];
}

export interface ViirsTileMetrics {
  productCode: string;
  granuleId: string;
  compositeType: string | null;
  meanRadiance: number | null;
  p95Radiance: number | null;
  glowPixelRatio: number | null;
}

export interface ViirsTileAsset {
  id: number;
  assetKey: string;
  hasData: boolean;
  objectKey: string | null;
  url: string | null;
  bounds: GeoBounds;
  width: number | null;
  height: number | null;
  sizeBytes: number | null;
  observedAt: string | null;
  metrics: ViirsTileMetrics | null;
}

export interface ViirsLatestResponse {
  dataset: DatasetInfo;
  count: number;
  tiles: ViirsTileAsset[];
}

export interface SatelliteTileMetrics {
  satelliteName: string;
  channel: string;
  areaCode: string;
  cloudCoveragePct: number | null;
  clearSkyRatio: number | null;
}

export interface SatelliteTileAsset {
  id: number;
  assetKey: string;
  objectKey: string | null;
  url: string | null;
  bounds: GeoBounds;
  width: number | null;
  height: number | null;
  sizeBytes?: number | null;
  metrics?: SatelliteTileMetrics | null;
  cloudCoveragePct?: number | null;
  clearSkyRatio?: number | null;
}

export interface SatelliteLatestResponse {
  observedAt: string;
  area: string;
  namespace: string;
  cloudCoveragePct: number | null;
  clearSkyRatio: number | null;
  tileCount: number;
  tiles: SatelliteTileAsset[];
}

export interface SatelliteFrame {
  observedAt: string;
  area: string;
  cloudCoveragePct: number | null;
  clearSkyRatio: number | null;
  tileCount: number;
  tiles: SatelliteTileAsset[];
}

export interface SatelliteFramesResponse {
  area: string;
  namespace: string;
  from: string | null;
  to: string | null;
  frameCount: number;
  frames: SatelliteFrame[];
}

export interface StayReviewSummary {
  count: number;
  avgRating: number | null;
  avgSkyClarity: number | null;
}

export interface StayItem {
  id: number | string;
  externalContentId?: string | null;
  title: string;
  addr1: string | null;
  addr2?: string | null;
  tel?: string | null;
  firstImage?: string | null;
  areaCode?: string | null;
  sigunguCode?: string | null;
  lat: number;
  lon: number;
  regionTag: string | null;
  lpEvalYear: number | null;
  lpValue: number | null;
  bortle: number | null;
  bortleName?: string | null;
  skyScore: number | null;
  naverPlaceId?: string | null;
  naverMapUrl: string;
  naverMapAppUrl: string;
  evaluatedAt: string | null;
  updatedAt: string | null;
  distanceKm?: number | null;
  reviewSummary?: StayReviewSummary | null;
}

export interface StayReviewItem {
  id: number;
  stayId: number;
  rating: number;
  skyClarityScore: number | null;
  visitedAt: string | null;
  cloudCoveragePctSnapshot: number | null;
  content: string | null;
  createdAt: string;
}

export interface ObservationMediaItem {
  id: number;
  observationLogId: number;
  objectKey: string;
  url: string | null;
  caption: string | null;
  sortOrder: number;
  isCover: boolean;
  width: number | null;
  height: number | null;
  sizeBytes: number | null;
  contentType: string;
  takenAt: string | null;
  createdAt: string;
}

export interface ObservationCloudAssetItem {
  assetId: number;
  displayOrder: number;
  observedAt: string | null;
  assetKey: string | null;
  objectKey: string | null;
  url: string | null;
  bounds: GeoBounds | null;
  cloudCoveragePct: number | null;
  clearSkyRatio: number | null;
  areaCode: string | null;
}

export interface ObservationSummary {
  id: number;
  stayId: number | null;
  title: string;
  tags: string[];
  equipmentInfo: string | null;
  status: "DRAFT" | "PUBLISHED";
  locationName: string;
  lat: number;
  lon: number;
  regionTag: string | null;
  observedStartAt: string;
  observedEndAt: string;
  skyClarityScore: number | null;
  bortleSnapshot: number | null;
  avgCloudCoveragePct: number | null;
  minCloudCoveragePct: number | null;
  coverMediaUrl: string | null;
  mediaCount: number;
  cloudAssetCount: number;
  createdAt: string;
  updatedAt: string;
}

export interface ObservationDetail extends ObservationSummary {
  content: string;
  stay: {
    id: number;
    externalContentId: string;
    title: string;
    addr1: string | null;
    regionTag: string | null;
    bortle: number | null;
    skyScore: number | null;
  } | null;
  media: ObservationMediaItem[];
  cloudAssets: ObservationCloudAssetItem[];
}
```
