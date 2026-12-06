# 광공해 지도 수동 배치 인터페이스 문서

David Lorenz 광공해 지도(`https://djlorenz.github.io/astronomy/lp/`)에서 **경계선 없는 전세계 고해상도(`1/120°`, `43,200 × 16,800 px`) 원본 PNG**를 수집해 `raw` 스토리지에 저장하고, 전세계(`위도 -65°~75°`, `경도 -180°~180°`) `10°×10°` Web Mercator RGBA 타일과 매니페스트를 생성하여 `public` 오브젝트 스토리지(로컬 MinIO / 운영 Cloudflare R2)에 업로드하는 수동 배치의 인터페이스 명세입니다.

---

## 1. 처리 파이프라인 구조

```text
[djlorenz.github.io/astronomy/lp/]
        │
        │  Phase 1: ingest_world_raw
        │  - 경계선 없는 world{year}.png (또는 .zip 내부 PNG) 탐색·다운로드
        │  - PNG 시그니처 및 43200x16800 풀 해상도 검증
        ▼
[raw 스토리지: starlight-raw/lightpollution/world{year}.png]
        │
        │  Phase 2: generate_world_tiles
        │  - 10°×10° 윈도우 단위 크롭 (메모리 절약) 및 Web Mercator 워핑
        │  - RGB 기준 알파 매핑 (순수 암흑/해양 타일은 hasData=false로 스킵)
        │  - PNG 타일(immutable) + tiles_manifest.json(max-age=60) 업로드
        ▼
[public 스토리지: starlight-public/lightpollution/*]
  ├── {year}_tile_{lat}_{lon}.png
  └── tiles_manifest.json
```

### 원본 파일 선택 규칙
- **포함**: `world{year}.png`, `world_{year}.png`, `world{year}.zip` (ZIP인 경우 내부의 경계선 없는 PNG 자동 추출)
- **제외**: 경계선 포함 버전(`world{year}B.png` 등 `*B` 접미사), 저/중해상도 버전(`_low`, `_med`, `1/40` 등)

---

## 2. 실행 인터페이스

수동 배치는 **Airflow DAG**와 **CLI 스크립트** 두 가지 인터페이스를 제공합니다. 두 인터페이스 모두 `packages/light_pollution/batch.py`의 동일한 핵심 로직과 `packages/storage` 추상화 계층을 사용합니다.

### 인터페이스 A: Airflow 수동 DAG (`light_pollution_dag`)
- **파일**: [airflow/dags/light_pollution_dag.py](../airflow/dags/light_pollution_dag.py)
- **스케줄**: `None` (수동 트리거 전용)
- **태스크 그래프**: `ingest_world_raw` → `generate_world_tiles`

#### `dag_run.conf` 입력 스키마 (모두 선택 항목)

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `year` | `int` | `2025` | 수집 대상 광공해 데이터 연도 |
| `index_url` | `string` | `https://djlorenz.github.io/astronomy/lp/` | 링크 탐색 대상 인덱스 페이지 URL |
| `source_url` | `string \| null` | `null` | 직접 다운로드 URL 지정 시 크롤링 생략 |
| `skip_download` | `bool` | `false` | `true`면 기존 `raw/lightpollution/world{year}.png`를 재사용해 타일만 재생성 |
| `require_full_res` | `bool` | `true` | `43200 × 16800` 해상도 강제 검증 여부 |
| `tile_size` | `int` | `10` | 격자 타일 크기(도 단위) |
| `lat_min` | `int` | `-65` | 타일 생성 최소 위도 (`-65` 이상) |
| `lat_max` | `int` | `75` | 타일 생성 최대 위도 (`75` 이하) |
| `lon_min` | `int` | `-180` | 타일 생성 최소 경도 (`-180` 이상) |
| `lon_max` | `int` | `180` | 타일 생성 최대 경도 (`180` 이하) |
| `tile_prefix` | `string` | `"lightpollution"` | `public` 버킷 내 타일 저장 경로 prefix |

#### 실행 예시 (Airflow CLI)
```bash
# 1) 기본값(2025년 전세계 경계선 없는 풀 해상도)으로 실행
docker compose exec airflow-webserver airflow dags trigger light_pollution_dag

# 2) 특정 설정(예: 한반도 영역만 빠른 테스트 — 전 세계 매니페스트 보호를 위해 별도 tile_prefix 지정)
docker compose exec airflow-webserver airflow dags trigger light_pollution_dag \
  --conf '{"year": 2025, "lat_min": 30, "lat_max": 40, "lon_min": 120, "lon_max": 130, "tile_prefix": "smoke-korea"}'
```

---

### 인터페이스 B: CLI 스크립트 (`scripts/run_light_pollution_batch.py`)
- **파일**: [scripts/run_light_pollution_batch.py](../scripts/run_light_pollution_batch.py)
- **필수 런타임 패키지**: `pillow`, `numpy`, `boto3`

#### CLI 옵션 목록

| 옵션 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `--year` | `2025` | 데이터 연도 |
| `--index-url` | `https://djlorenz.github.io/astronomy/lp/` | 크롤링 대상 페이지 URL |
| `--source-url` | `None` | 직접 다운로드 URL (지정 시 크롤링 생략) |
| `--local-file` | `None` | 로컬 PNG 파일을 `raw`에 업로드 후 타일 생성 (HTTP 다운로드 생략) |
| `--skip-download` | `false` | `raw` 버킷의 기존 `lightpollution/world{year}.png` 재사용 |
| `--allow-non-fullres` | `false` | `43200 × 16800` 외 해상도 허용 (테스트용) |
| `--tile-size` | `10` | 격자 타일 크기(도) |
| `--lat-min` / `--lat-max` | `-65` / `75` | 위도 범위 |
| `--lon-min` / `--lon-max` | `-180` / `180` | 경도 범위 |
| `--tile-prefix` | `lightpollution` | `public` 스토리지 prefix |

#### 실행 예시
```bash
# Airflow 컨테이너(pillow, numpy, boto3 설치됨)에서 전세계 배치 실행
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_light_pollution_batch.py --year 2025

# 지역 스모크 테스트 (전 세계 tiles_manifest.json 덮어쓰기 방지를 위해 --tile-prefix 분리)
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_light_pollution_batch.py \
  --year 2025 --lat-min 30 --lat-max 40 --lon-min 120 --lon-max 130 --tile-prefix smoke-korea

# 로컬 Python 환경에서 실행 (MinIO 기준)
STORAGE_BACKEND=s3 \
S3_ENDPOINT_URL=http://localhost:9000 \
S3_ACCESS_KEY_ID=<S3_ACCESS_KEY_ID> \
S3_SECRET_ACCESS_KEY=<S3_SECRET_ACCESS_KEY> \
S3_PUBLIC_BASE_URL=http://localhost:9000/starlight-public \
python scripts/run_light_pollution_batch.py --year 2025
```

#### 표준 출력 (JSON Summary)
```json
{
  "ingest": {
    "year": 2025,
    "sourceUrl": "https://djlorenz.github.io/astronomy/lp2025/world2025.png",
    "sizeBytes": 14609522,
    "width": 43200,
    "height": 16800,
    "bitDepth": 4,
    "colorType": 3,
    "rawKey": "lightpollution/world2025.png",
    "rawUri": "s3://starlight-raw/lightpollution/world2025.png",
    "skippedDownload": false
  },
  "tiles": {
    "backend": "s3",
    "year": 2025,
    "ppd": 120.0,
    "generatedTiles": 248,
    "skippedEmptyTiles": 256,
    "totalGridCells": 504,
    "manifestKey": "lightpollution/tiles_manifest.json",
    "manifestUrl": "http://localhost:9000/starlight-public/lightpollution/tiles_manifest.json"
  }
}
```

---

## 3. 환경변수 계약

| 변수명 | 로컬(MinIO) 예시 | 운영(Cloudflare R2) 예시 |
| :--- | :--- | :--- |
| `STORAGE_BACKEND` | `s3` | `s3` |
| `S3_ENDPOINT_URL` | `http://minio:9000` | `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `S3_REGION` | `us-east-1` | `auto` |
| `S3_ACCESS_KEY_ID` | `<MINIO_ACCESS_KEY>` | `<R2_ACCESS_KEY_ID>` |
| `S3_SECRET_ACCESS_KEY` | `<MINIO_SECRET_KEY>` | `<R2_SECRET_ACCESS_KEY>` |
| `S3_RAW_BUCKET` | `starlight-raw` | `starlight-raw` |
| `S3_PUBLIC_BUCKET` | `starlight-public` | `starlight-public` |
| `S3_PRIVATE_BUCKET` | `starlight-private` | `starlight-private` |
| `S3_PUBLIC_BASE_URL` | `http://localhost:9000/starlight-public` | `https://cdn.example.com` |

---

## 4. 스토리지 산출물 계약

### 오브젝트 키 및 HTTP 헤더
| 버킷 | 오브젝트 키 | Content-Type | Cache-Control |
| :--- | :--- | :--- | :--- |
| `starlight-raw` | `lightpollution/world{year}.png` | `image/png` | (비공개 버킷) |
| `starlight-public` | `lightpollution/{year}_tile_{lat}_{lon}.png` | `image/png` | `public, max-age=31536000, immutable` |
| `starlight-public` | `lightpollution/tiles_manifest.json` | `application/json; charset=utf-8` | `public, max-age=60` |

### `tiles_manifest.json` 스키마
```json
{
  "year": 2025,
  "source": "https://djlorenz.github.io/astronomy/lp2025/world2025.png",
  "resolutionDeg": 0.008333,
  "ppd": 120.0,
  "tileSizeDeg": 10,
  "latMin": -65,
  "latMax": 75,
  "lonMin": -180,
  "lonMax": 180,
  "updatedAt": "2026-12-05T04:55:00Z",
  "tiles": {
    "35_120": {
      "hasData": true,
      "file": "2025_tile_35_120.png",
      "url": "http://localhost:9000/starlight-public/lightpollution/2025_tile_35_120.png",
      "bounds": [35, 45, 120, 130],
      "width": 1200,
      "height": 1571,
      "sizeKb": 142.8
    },
    "-65_-180": {
      "hasData": false,
      "bounds": [-65, -55, -180, -170]
    }
  }
}
```
- FastAPI `GET /api/layers/config`는 `viirs.manifestPath`로 `lightpollution/tiles_manifest.json`의 공개 URL을 자동 반환합니다.

---

## 5. 오류 처리 및 멱등성
- **원본 검증 실패 시 즉시 중단**: PNG 시그니처 불일치 또는 `require_full_res=True` 상태에서 해상도가 `43200 × 16800`이 아니면 `ValueError`를 발생시켜 잘못된 이미지가 `raw`/`public`에 반영되는 것을 차단합니다.
- **재실행 멱등성**: 동일한 연도/범위로 재실행 시 동일 키에 덮어쓰기(upsert)되며, 매니페스트는 모든 타일 업로드가 완료된 마지막 단계에 1회 갱신됩니다.
- **부분 재실행 지원**: 원본은 이미 `raw`에 올라가 있고 타일링 로직만 변경된 경우 `--skip-download` (또는 `dag_run.conf`의 `"skip_download": true`)로 다운로드 없이 타일만 재생성할 수 있습니다.
- **지역 테스트 시 경로 분리**: `--lat-min`/`--lat-max`/`--lon-min`/`--lon-max`로 일부 영역만 테스트할 때는 전 세계 운영 매니페스트(`lightpollution/tiles_manifest.json`)를 덮어쓰지 않도록 `--tile-prefix smoke-korea` 등 별도 prefix를 지정하는 것을 권장합니다.
