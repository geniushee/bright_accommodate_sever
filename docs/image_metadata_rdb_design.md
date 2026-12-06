# 이미지 메타데이터 RDB 추상화 및 캐시 서빙 설계 문서

Starlight Stay 백엔드에서 관리하는 3종 지도 이미지 자산(**광공해 타일**, **NASA VIIRS**, **천리안 2A호 위성 구름**)의 기존 매니페스트 구조를 비교·분석하고, 공통분모를 추상화한 RDB 데이터 모델(ERD)과 캐시 기반 서빙 아키텍처를 정의합니다.

---

## 1. 기존 3종 매니페스트 비교

현재 오브젝트 스토리지에 파일 형태로 저장되는 3종 이미지의 메타데이터/매니페스트 구조입니다.

### 1-1. 광공해 타일 (`lightpollution/tiles_manifest.json`)
```json
{
  "year": 2025,
  "source": "https://djlorenz.github.io/astronomy/lp2025/world2025.png",
  "resolutionDeg": 0.008333,
  "ppd": 120.0,
  "tileSizeDeg": 10,
  "latMin": 5,
  "latMax": 65,
  "lonMin": 90,
  "lonMax": 160,
  "updatedAt": "2026-12-05T05:36:26Z",
  "tiles": {
    "35_120": {
      "hasData": true,
      "file": "2025_tile_35_120.png",
      "url": "http://localhost:9000/starlight-public/lightpollution/2025_tile_35_120.png",
      "bounds": [35, 45, 120, 130],
      "width": 1200,
      "height": 1571,
      "sizeKb": 163.3
    },
    "5_150": {
      "hasData": false,
      "bounds": [5, 15, 150, 160]
    }
  }
}
```

### 1-2. NASA VIIRS Black Marble (`viirs/202501_meta.json`)
```json
{
  "title": "NASA VIIRS Black Marble 2025 Nighttime Lights",
  "product": "VNP46A3",
  "granule": "VNP46A3.A2025001.h30v05.002.2026077004206.h5",
  "imagePath": "http://localhost:9000/starlight-public/viirs/202501_tile_030_120.png",
  "bounds": { "south": 30.0, "north": 40.0, "west": 120.0, "east": 130.0 },
  "width": 2400,
  "height": 2925,
  "fileSizeKb": 2410.6
}
```

### 1-3. 천리안 2A호 위성 구름 (`cloud/latest_meta.json` & `cloud/manifests/YYYYMMDD.json`)
```json
// latest_meta.json
{
  "observedAt": "2026-12-05T03:50:00Z",
  "imagePath": "http://localhost:9000/starlight-public/cloud/20261205/0350.png",
  "bounds": { "south": 28.0, "north": 44.0, "west": 120.0, "east": 134.0 },
  "isMock": false,
  "updatedAt": "2026-12-05T03:52:10Z"
}

// manifests/20261205.json
{
  "date": "2026-12-05",
  "updatedAt": "2026-12-05T03:52:10Z",
  "count": 2,
  "frames": [
    {
      "observedAt": "2026-12-05T03:40:00Z",
      "imagePath": "http://localhost:9000/starlight-public/cloud/20261205/0340.png",
      "bounds": { "south": 28.0, "north": 44.0, "west": 120.0, "east": 134.0 },
      "isMock": false
    }
  ]
}
```

### 1-4. 3종 매니페스트 항목별 비교표

| 비교 항목 | 광공해 타일 (`tiles_manifest`) | NASA VIIRS (`nasa_*_meta`) | 위성 구름 (`latest_meta` / 일별 `manifest`) | RDB 추상화 방향 |
| :--- | :--- | :--- | :--- | :--- |
| **갱신 주기** | 연 1회 (수동 배치) | 연 1회 (수동 배치) | **10분 주기** (실시간 시계열) | `observed_at`(시계열) + `reference_year`(연간) |
| **이미지 구성** | 다중 격자 타일 (`10°×10°`, 수십~수백 장) | 단일/그래뉼 오버레이 (1~수 장) | 시계열 단일 오버레이 (하루 144장) | 1개 이미지 파일 = 1개 `map_image_assets` 행 |
| **영역(Bounds) 표현** | 배열 `[latMin, latMax, lonMin, lonMax]` | 객체 `{south, north, west, east}` | 객체 `{south, north, west, east}` | **공통 4개 컬럼** (`south`, `north`, `west`, `east`) |
| **파일 경로 표현** | `file` + `url` (전체 URL 포함) | `imagePath` (전체 URL) | `imagePath` (전체 URL) | **`object_key`만 저장**, URL은 API 응답 시 조합 |
| **해상도/용량** | `width`, `height`, `sizeKb` | `width`, `height`, `fileSizeKb` | 미기록 | **공통 컬럼** (`width`, `height`, `size_bytes`) |
| **빈 데이터 표현** | `hasData: false` (파일 없음) | 없음 | 없음 | `has_data` 플래그 (`object_key` nullable) |
| **원본 추적** | `source` (상위 1개) | `granule` | 미기록 (`raw` 별도 저장) | `dataset.raw_object_key` + `asset.raw_object_key` |
| **분석/통계 메타** | 없음 | 없음 | 없음 | **도메인별 1:1 확장 테이블**에 사전 계산값 저장 |

---

## 2. 공통분모 추상화 설계 원칙

3종 이미지는 성격이 달라 보이지만 모두 **"지리적 좌표 범위(Bounding Box)를 가지고 오브젝트 스토리지에 저장되는 지도 오버레이 이미지"**라는 강한 공통분모를 가집니다.

### 추상화 계층 (Class Table Inheritance 패턴)
1. **데이터셋/배치 계층 (`image_datasets`)**
   - 배치 1회 실행 또는 연간 데이터 버전을 관리합니다.
   - `is_active` 플래그로 신규 배치 적재 완료 후 원자적 버전 전환(Blue-Green) 및 롤백이 가능합니다.
2. **공통 이미지 자산 계층 (`map_image_assets`)**
   - 광공해 타일·VIIRS 오버레이·위성 구름 프레임 모두를 하나의 공통 엔티티로 추상화합니다.
   - **공통 기능 일원화**:
     - 지도 Viewport(`south`, `north`, `west`, `east`) 교차 검색
     - 오브젝트 스토리지 `object_key` 관리 및 고아(orphan) 파일 정리
     - `S3_PUBLIC_BASE_URL` 조합을 통한 로컬(MinIO) ↔ 운영(Cloudflare R2) 무중단 전환
     - 캐시 버전(`etag` / `updated_at`) 기반 HTTP 캐시 제어
3. **도메인별 1:1 확장 계층 (강한 타입 + 전용 인덱스)**
   - 공통 테이블에 `JSONB` 하나만 두면 인덱스/조인 효율이 떨어지므로, 도메인 고유의 분석 속성만 1:1 확장 테이블로 분리합니다.
   - `lp_tile_metrics`: Bortle 등급 분포·청정 비율·카테고리 (숙소/리뷰 연계)
   - `viirs_overlay_metrics`: NASA 제품/그래뉼·야간 조도(Radiance) 통계
   - `satellite_cloud_metrics`: 위성 채널·구름량·권역별 구름 밀도 (시간/위치 분석)

---

## 3. 데이터 모델 (ERD)

**도메인 경계 원칙**:
- **이미지 자산 도메인**(`image_datasets` → `map_image_assets` → `*_metrics`)은 지도 레이어 서빙·공간/시간 조회·배치 버전 관리만 책임집니다.
- **숙소·리뷰 도메인**(`stays`, `stay_reviews`)은 지도 이미지 도메인(`image_datasets`, `map_image_assets`)과 **완전히 독립(FK 없음)**시킵니다.
  - 숙소의 광공해·별관측 평가 점수와 평가 기준 연도(`lp_eval_year`, `lp_value`, `bortle`, `sky_score`, `evaluated_at`)는 `stays` 테이블의 컬럼으로 직접 관리합니다.
  - 리뷰 시점의 구름 정보는 `visited_at`과 구름량 스냅샷 수치(`cloud_coverage_pct_snapshot`)로 보관하여, 이미지 데이터셋 갱신이나 오래된 위성 PNG 삭제와 무관하게 숙소/리뷰 무결성이 유지됩니다.
- **관측지 기록(블로그) 도메인**(`observation_logs`, `observation_log_media`, `observation_log_cloud_assets`):
  - 숙소 연결(`stay_id`, nullable FK)과 자유 위치 지정(`location_name`, `lat`, `lon`)을 모두 지원하며, 제목·본문(Markdown)·태그·업로드 이미지(`observation_log_media`)를 포함한 블로그 글 형태로 구성합니다.
  - 관측 시간을 **시작~종료 범위(`observed_start_at` ~ `observed_end_at`)**로 기록하여, 해당 구간의 10분 단위 위성 구름 프레임(`map_image_assets.observed_at BETWEEN observed_start_at AND observed_end_at`)을 타임랩스로 조회하거나 `observation_log_cloud_assets`(N:M)로 직접 연결할 수 있습니다.

```mermaid
erDiagram
    image_datasets ||--o{ map_image_assets : "produces"
    map_image_assets ||--o| lp_tile_metrics : "light_pollution_ext"
    map_image_assets ||--o| viirs_overlay_metrics : "viirs_ext"
    map_image_assets ||--o| satellite_cloud_metrics : "satellite_ext"

    stays ||--o{ stay_reviews : "has_reviews"
    stays |o--o{ observation_logs : "optional_stay"
    observation_logs ||--o{ observation_log_media : "has_uploads"
    observation_logs ||--o{ observation_log_cloud_assets : "attaches_cloud_range"
    map_image_assets ||--o{ observation_log_cloud_assets : "referenced_in_range"

    image_datasets {
        bigserial id PK
        varchar layer_type "LIGHT_POLLUTION | NASA_VIIRS | SATELLITE_CLOUD"
        varchar namespace "production | test"
        int reference_year "nullable for realtime"
        varchar source_name "djlorenz | nasa_vnp46a4 | kma_gk2a"
        text source_url
        text raw_object_key
        double ppd "pixels per degree"
        int tile_size_deg "nullable for single overlay"
        boolean is_active
        timestamptz created_at
    }

    map_image_assets {
        bigserial id PK
        bigint dataset_id FK
        varchar layer_type "LIGHT_POLLUTION | NASA_VIIRS | SATELLITE_CLOUD"
        varchar asset_key "unique logical key e.g. 35_120 or 202612050350"
        boolean has_data "false for skipped ocean tiles"
        text object_key "public relative key without domain"
        text raw_object_key "nullable raw reference"
        double south
        double north
        double west
        double east
        int width
        int height
        bigint size_bytes
        varchar content_type
        varchar etag
        timestamptz observed_at "nullable, indexed for timeseries"
        boolean is_mock
        timestamptz created_at
        timestamptz updated_at
    }

    lp_tile_metrics {
        bigint asset_id PK,FK
        varchar tile_key "e.g. 35_120"
        int grid_lat
        int grid_lon
        smallint min_bortle "1..9"
        smallint max_bortle "1..9"
        real avg_bortle
        real dark_sky_ratio "Bortle <= 4 pixel ratio 0..1"
        varchar dark_category "EXCELLENT | GOOD | MODERATE | URBAN"
        jsonb bortle_histogram "grade to pixel ratio map"
    }

    viirs_overlay_metrics {
        bigint asset_id PK,FK
        varchar product_code "e.g. VNP46A4"
        varchar granule_id "e.g. VNP46A4.A2025001.h30v05..."
        varchar composite_type "NearNadir_Composite_Snow_Free"
        real mean_radiance
        real p95_radiance
        real glow_pixel_ratio
    }

    satellite_cloud_metrics {
        bigint asset_id PK,FK
        varchar satellite_name "GK2A"
        varchar channel "IR105"
        varchar area_code "ko | ea"
        real cloud_coverage_pct "0..100"
        real clear_sky_ratio "0..1"
        jsonb regional_cloud_stats "region code to cloud pct"
    }

    stays {
        bigserial id PK
        varchar external_content_id "TourAPI contentid, UNIQUE"
        varchar title
        text addr1
        double lat
        double lon
        varchar region_tag
        int lp_eval_year "evaluation reference year e.g. 2025"
        smallint lp_value "0..15 measured at stay lat/lon"
        smallint bortle "1..9 Bortle scale"
        real sky_score "overall stargazing evaluation score 0..100"
        timestamptz evaluated_at "last light pollution evaluation timestamp"
        timestamptz updated_at
    }

    stay_reviews {
        bigserial id PK
        bigint stay_id FK
        smallint rating
        smallint sky_clarity_score
        timestamptz visited_at "matches satellite observed_at when needed"
        real cloud_coverage_pct_snapshot "nullable snapshot value at visit"
        text content
        timestamptz created_at
    }

    observation_logs {
        bigserial id PK
        bigint stay_id FK "nullable, ON DELETE SET NULL"
        varchar title "blog post title"
        text content "blog body (Markdown/HTML)"
        jsonb tags "e.g. milkyway, perseids"
        varchar equipment_info "nullable camera/telescope note"
        varchar status "DRAFT | PUBLISHED"
        varchar location_name "spot name or stay title"
        double lat "required, copied from stay or custom point"
        double lon "required, copied from stay or custom point"
        varchar region_tag
        timestamptz observed_start_at "observation window start (UTC)"
        timestamptz observed_end_at "observation window end (UTC)"
        smallint sky_clarity_score "1..5 observed clarity"
        smallint bortle_snapshot "1..9 light pollution snapshot at spot"
        real avg_cloud_coverage_pct "0..100 avg cloud pct over window"
        real min_cloud_coverage_pct "0..100 min cloud pct over window"
        timestamptz created_at
        timestamptz updated_at
    }

    observation_log_media {
        bigserial id PK
        bigint observation_log_id FK "ON DELETE CASCADE"
        text object_key "public storage key e.g. observations/{id}/{uuid}.webp"
        varchar caption
        int sort_order
        boolean is_cover
        int width
        int height
        bigint size_bytes
        varchar content_type
        timestamptz taken_at "nullable EXIF capture timestamp"
        timestamptz created_at
    }

    observation_log_cloud_assets {
        bigint observation_log_id PK,FK "ON DELETE CASCADE"
        bigint satellite_asset_id PK,FK "ref map_image_assets, ON DELETE CASCADE"
        int display_order
        timestamptz created_at
    }
```

### 주요 인덱스 전략
- **공간 Viewport 조회 (공통)**:
  - `idx_assets_layer_bbox ON map_image_assets (layer_type, dataset_id, has_data, south, north, west, east)`
  - 추후 PostGIS 도입 시 `bbox_geom GEOMETRY(Polygon, 4326)` + `GIST` 인덱스로 확장 가능
- **위성 구름 시계열 조회**:
  - `uq_assets_dataset_key UNIQUE (dataset_id, asset_key)`
  - `idx_assets_layer_observed ON map_image_assets (layer_type, observed_at DESC)`
- **광공해 청정 등급 필터링**:
  - `idx_lp_metrics_bortle ON lp_tile_metrics (dark_category, min_bortle, dark_sky_ratio DESC)`
- **숙소 평가 점수·연도 조회**:
  - `idx_stays_eval_bortle ON stays (lp_eval_year, bortle, sky_score DESC)`
  - `idx_stays_bortle_coords ON stays (bortle, lat, lon)`
- **관측지 블로그 시공간 조회**:
  - `idx_obs_logs_window ON observation_logs (status, observed_start_at DESC, observed_end_at)`
  - `idx_obs_logs_coords ON observation_logs (lat, lon)`
  - `idx_obs_logs_stay_id ON observation_logs (stay_id)`
  - `idx_obs_media_log_order ON observation_log_media (observation_log_id, sort_order)`
- **구름 적은 시점 분석**:
  - `idx_sat_metrics_clear ON satellite_cloud_metrics (area_code, clear_sky_ratio DESC)`

---

## 4. 서빙 및 캐시 아키텍처

```text
                       ┌───────────────────────────────────────────────┐
                       │  Object Storage + CDN (MinIO / Cloudflare R2) │
                       │  • 실제 PNG 바이너리 직접 서빙                  │
                       │  • Cache-Control: max-age=31536000, immutable │
                       └───────────────────────▲───────────────────────┘
                                               │ (2) 프론트가 URL로 이미지 직접 다운로드
[Airflow Batch]                                │
  ├─ PNG 업로드 ───────────────────────────────┘
  └─ 메타/통계 UPSERT ─▶ [PostgreSQL: starlight DB]
                                   │
                            (TTL 캐시 / Redis)
                                   ▼
                            [FastAPI Server] ──(1) 메타 + 공개 URL + 분석 JSON──▶ [React Frontend]
```

### 레이어별 캐시 전략

| 조회 대상 | API 엔드포인트 예시 | 캐시 계층 & TTL | 무효화 시점 |
| :--- | :--- | :--- | :--- |
| **광공해 타일 목록 (Viewport + Bortle 필터)** | `GET /api/assets/light-pollution/tiles?south=...&north=...&west=...&east=...&max_bortle=4` | 서버 메모리/Redis **1시간** + HTTP `Cache-Control: public, max-age=300` | `light_pollution_dag` 신규 데이터셋 활성화 시 |
| **NASA VIIRS 오버레이** | `GET /api/assets/viirs/latest` | 서버 메모리/Redis **1시간** + HTTP `max-age=300` | VIIRS 배치 갱신 시 |
| **최신 위성 구름** | `GET /api/assets/satellite/latest?area=ko` | 서버 메모리/Redis **30초** + HTTP `max-age=30` | 10분 주기 수집 완료 시 또는 TTL 만료 |
| **구간별 위성 구름 / 타임랩스** | `GET /api/assets/satellite/frames?from=...&to=...&max_cloud_pct=30` | 과거 구간 **10분**, 현재 포함 구간 **30초** | TTL 만료 |
| **실제 PNG 이미지 파일** | `https://<S3_PUBLIC_BASE_URL>/<object_key>` | **CDN + 브라우저 1년 (`immutable`)** | 불변 키 사용 (FastAPI 미경유) |

---

## 5. 기존 대비 기대 효과

1. **주소 유실 방지 및 스토리지 이전 무중단**: DB에 `object_key`만 보관하고 API에서 `S3_PUBLIC_BASE_URL`을 합성하므로, MinIO → Cloudflare R2 → 커스텀 도메인 변경 시 DB 데이터 수정이 필요 없습니다.
2. **파일명 파싱 제거 & 속성 기반 검색**: `2025_tile_35_120.png` 같은 파일명 규칙에 의존하지 않고, "Bortle 3 이하 비율이 50% 이상인 타일", "특정 시간대에 구름량이 20% 미만인 시점"을 SQL로 즉시 조회할 수 있습니다.
3. **도메인 완전 독립성**: `stays`와 `stay_reviews`는 지도 이미지 도메인(`image_datasets`, `map_image_assets`)과 어떠한 FK도 맺지 않으므로, 광공해 데이터셋 교체나 오래된 위성 PNG 삭제 시에도 숙소/리뷰 데이터와 무관하게 독립적으로 운영할 수 있습니다.
4. **응답 속도 극대화**: 프론트엔드가 매번 전체 매니페스트 JSON을 내려받아 필터링할 필요 없이, 캐시된 FastAPI가 현재 화면에 필요한 2~6장의 이미지 URL과 통계만 반환하고 실제 이미지는 CDN에서 병렬 로딩합니다.

---

## 6. 단계별 적용 로드맵

- **Step 1 (DB 기반 구축)**: PostgreSQL 컨테이너에 서비스 전용 `starlight` DB 생성, SQLAlchemy + Alembic 마이그레이션으로 위 ERD 스키마 적용
- **Step 2 (배치 적재 연동)**:
  - 광공해 배치 시 타일별 Bortle 통계(`lp_tile_metrics`) 계산 및 `map_image_assets` UPSERT
  - 위성 배치 시 구름량(`satellite_cloud_metrics`) 계산 및 `map_image_assets` UPSERT
  - NASA VIIRS 배치 시 조도 통계(`viirs_overlay_metrics`) 계산 및 UPSERT
- **Step 3 (캐시 적용 API 전환)**: Viewport/시간/속성 필터 API 구현 + `TTLCache`(추후 Redis 교체 가능한 인터페이스) 적용, 기존 `/api/layers/config`는 하위 호환 유지
- **Step 4 (숙소/리뷰/관측지 블로그 RDB 전환)**: `stays` 테이블에 연도(`lp_eval_year`)·광공해 등급(`lp_value`, `bortle`)·평가 점수(`sky_score`) 적재, `stay_reviews` 및 `observation_logs` / `observation_log_media` / `observation_log_cloud_assets` (블로그 글·이미지 업로드 + `observed_start_at ~ observed_end_at` 구름 타임랩스 범위 매칭) API 구현
