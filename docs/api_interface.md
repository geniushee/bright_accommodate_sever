# Starlight Stay API 인터페이스 명세서

프론트엔드 개발 및 연동을 위한 `bright_accommodate_sever` (FastAPI)의 **현재 구현 완료된 전체 API 명세**입니다.  
기준 코드: `app/main.py`, `app/routers/assets.py`, `app/cache.py`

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
| **숙소** | `GET` | `/api/stays/nearby` | 좌표 기준 인근 청정(Bortle ≤ N) 숙소 검색 | 60초 |
| **숙소** | `GET` | `/api/stays/{stay_id}` | 숙소 단건 상세 조회 | 60초 |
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

## 5. 숙소 API

> 현재는 오브젝트 스토리지(`public/stays/bortle5_stays_100.json`) 기반이며, Step 4에서 `stays` RDB 테이블 기반으로 확장될 예정입니다.

### 5-1. `GET /api/stays/nearby`
중심 좌표`(lat, lon)` 기준 가까운 Bortle ≤ `max_bortle` 청정 숙소 목록을 거리순으로 반환합니다.

**Query Parameters**
| 파라미터 | 타입 | 필수 | 기본값 | 설명 |
| :--- | :--- | :---: | :--- | :--- |
| `lat` | float | **Y** | - | 중심 위도 |
| `lon` | float | **Y** | - | 중심 경도 |
| `limit` | int | N | `10` | 반환 개수 (`1..50`) |
| `max_bortle` | int | N | `5` | 최대 Bortle 등급 (`1..9`) |

**Response `200 OK`**
```json
[
  {
    "id": "2754321",
    "title": "별빛산장 펜션",
    "addr1": "강원특별자치도 영월군 ...",
    "addr2": "",
    "tel": "033-000-0000",
    "firstimage": "http://tong.visitkorea.or.kr/...",
    "lat": 37.1842,
    "lon": 128.4621,
    "lpValue": 3,
    "bortle": 3,
    "bortleName": "Bortle 3 (시골 밤하늘, 은하수 선명)",
    "regionTag": "별마로천문대권",
    "areacode": "32",
    "sigungucode": "8",
    "distanceKm": 4.2
  }
]
```

### 5-2. `GET /api/stays/{stay_id}`
특정 `stay_id`(TourAPI `contentid`)의 숙소 상세 정보를 반환합니다. 존재하지 않으면 `404 Not Found`.

---

## 6. 하위 호환(Legacy) API

기존 프론트엔드 호환을 위해 유지 중인 엔드포인트입니다. 신규 화면은 **4절 `/api/assets/*`** 사용을 권장합니다.

| Method | Path | 설명 |
| :---: | :--- | :--- |
| `GET` | `/api/layers/config` | 광공해 매니페스트 URL, NASA 단일 이미지 URL, 위성 `latest_meta.json` URL 반환 |
| `GET` | `/api/satellite/meta` | `public/cloud/latest_meta.json` 원본 JSON 반환 |
| `GET` | `/api/test/satellite/meta` | `public/test/cloud/latest_meta.json` 원본 JSON 반환 |
| `GET` | `/api/satellite/manifests/{date_str}?test=false` | `YYYY-MM-DD` / `YYYYMMDD` 일별 매니페스트 원본 JSON 반환 |

---

## 7. 프론트엔드 TypeScript 타입 정의 (복사 사용)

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

export interface StayItem {
  id: string;
  title: string;
  addr1: string;
  addr2: string;
  tel: string;
  firstimage: string;
  lat: number;
  lon: number;
  lpValue: number;
  bortle: number;
  bortleName: string;
  regionTag: string;
  areacode: string;
  sigungucode: string;
  distanceKm?: number;
}
```
