# NASA Black Marble VNP46A3 수동 배치 인터페이스 문서

NASA LAADS DAAC API v2 (`https://ladsweb.modaps.eosdis.nasa.gov/tools-and-services/api-v2/quick-start-guide/`)를 사용하여 **VNP46A3 (VIIRS/NPP Monthly Lunar BRDF-Adjusted Nighttime Lights, 10°×10° 격자 HDF5)** 파일을 구역별로 탐색·다운로드하고 `raw` 오브젝트 스토리지(로컬 MinIO / 운영 Cloudflare R2)에 적재하는 수동 배치 명세입니다.

기본 수집 구역은 **동아시아(`위도 20°~50°`, `경도 100°~150°`, 타일 `h28~h32`, `v04~v06` 총 15개)**로 설정되어 있으며, 광공해 지도 배치(`light_pollution_dag`)와 동일하게 `lat_min`/`lat_max`/`lon_min`/`lon_max` 또는 `region` 프리셋으로 원하는 구역만 선택 수집할 수 있습니다.

---

## 1. 처리 파이프라인 구조

```text
[NASA LAADS DAAC API v2]
  https://ladsweb.modaps.eosdis.nasa.gov
        │
        │  Phase 1: discover_vnp46a3_files
        │  - GET /api/v2/content/details
        │    ?products=VNP46A3
        │    &temporalRanges=YYYY-MM-DD..YYYY-MM-DD
        │    &regions=[BBOX]W<lon_min> N<lat_max> E<lon_max> S<lat_min>
        │    &archiveSets=5200
        │  - 10°×10° 타일(hXXvYY) 교차 검증 및 페이지네이션 처리
        ▼
  Phase 2: download_vnp46a3_files
        │  - GET <downloadsLink> (또는 /api/v2/content/archives/<filename>)
        │    Headers:
        │      Authorization: Bearer <NASA_EARTHDATA_TOKEN>
        │      X-Requested-With: XMLHttpRequest
        │  - 1MB 청크 스트리밍 다운로드 (임시 스테이징 디렉터리 사용, RAM 버퍼링 방지)
        │  - HDF5 매직 바이트(\x89HDF\r\n\x1a\n) 검증 후 업로드
        ▼
[raw 스토리지: starlight-raw/viirs/]
  ├── {year}/VNP46A3.A{YYYYDDD}.h{HH}v{VV}.{CCC}.{PROD}.h5
  └── manifests/{region_or_bounds}_{temporal}_manifest.json
```

---

## 2. 지원 구역 프리셋 및 좌표 지정

`light_pollution_dag`와 동일하게 `lat_min`, `lat_max`, `lon_min`, `lon_max`를 직접 지정할 수 있으며, 자주 쓰는 구역은 `region` 프리셋도 지원합니다.

| `region` 프리셋 | 위도 범위 (`lat`) | 경도 범위 (`lon`) | 대상 타일 (`10°×10°`) | 비고 |
| :--- | :--- | :--- | :--- | :--- |
| **`east_asia` (기본값)** | `20 ~ 50` | `100 ~ 150` | `h28..h32`, `v04..v06` (15타일) | 한국·일본·중국 동부·대만·몽골 |
| `korea` | `30 ~ 40` | `120 ~ 130` | `h30v05` (1타일) | 한반도 단일 타일 |
| `japan` | `30 ~ 50` | `120 ~ 150` | `h30..h32`, `v04..v05` (6타일) | 한반도 + 일본 열도 |
| `southeast_asia` | `-10 ~ 20` | `90 ~ 140` | `h27..h31`, `v07..v09` (15타일) | 동남아시아 |
| `global` | `-60 ~ 70` | `-180 ~ 180` | `h00..h35`, `v02..v14` | 전세계 거주 위도대 |

> 우선순위: 명시적 `lat_min`/`lat_max`/`lon_min`/`lon_max` > `region` 프리셋 > 환경변수 기본값(`VNP46A3_LAT_*`, `VNP46A3_LON_*`, 기본 동아시아)

---

## 3. 실행 인터페이스

### 인터페이스 A: Airflow 수동 DAG (`vnp46a3_collector_dag`)
- **파일**: [airflow/dags/vnp46a3_collector_dag.py](../airflow/dags/vnp46a3_collector_dag.py)
- **스케줄**: `None` (수동 트리거 전용)
- **태스크 그래프**: `discover_vnp46a3_files` → `download_vnp46a3_files`

#### `dag_run.conf` 입력 스키마 (모두 선택 항목)

| 키 | 타입 | 기본값 | 설명 |
| :--- | :--- | :--- | :--- |
| `year` | `int` | `2025` | 수집 대상 연도 (`VNP46A3_DEFAULT_YEAR`) |
| `month` | `int \| null` | `null` | 수집 대상 월 (`1~12`, 미지정 시 해당 연도 전체) |
| `temporal_range` | `string \| null` | `null` | 직접 기간 지정 (`YYYY-MM-DD..YYYY-MM-DD`, 지정 시 `year`/`month` 우선) |
| `region` | `string \| null` | `null` | 구역 프리셋 (`east_asia`, `korea`, `japan`, `southeast_asia`, `global`) |
| `lat_min` / `lat_max` | `float \| null` | `20` / `50` | 위도 범위 오버라이드 (기본 동아시아) |
| `lon_min` / `lon_max` | `float \| null` | `100` / `150` | 경도 범위 오버라이드 (기본 동아시아) |
| `product` | `string` | `"VNP46A3"` | LAADS 제품명 (`VNP46A3_PRODUCT`) |
| `archive_set` | `string` | `"5200"` | LAADS Collection / Archive Set (`VNP46A3_ARCHIVE_SET`, 빈 문자열 시 미전송) |
| `raw_prefix` | `string` | `"viirs"` | `raw` 버킷 내 저장 경로 prefix |
| `overwrite` | `bool` | `false` | `false`면 이미 `raw` 버킷에 존재하는 `.h5` 파일은 재다운로드 스킵 |
| `dry_run` | `bool` | `false` | `true`면 탐색 결과만 확인하고 다운로드/업로드 생략 |
| `strict_tile_filter` | `bool` | `true` | 요청 바운딩박스와 실제 교차하는 `hXXvYY` 타일만 엄격 필터링 |

#### 실행 예시 (Airflow CLI)
```bash
# 1) 기본값(동아시아 20..50N, 100..150E)으로 2025년 1월 VNP46A3 수집
docker compose exec airflow-webserver airflow dags trigger vnp46a3_collector_dag \
  --conf '{"year": 2025, "month": 1}'

# 2) 한반도 단일 타일(h30v05) 드라이런 확인
docker compose exec airflow-webserver airflow dags trigger vnp46a3_collector_dag \
  --conf '{"year": 2025, "month": 1, "region": "korea", "dry_run": true}'

# 3) 사용자 지정 좌표 범위로 수집
docker compose exec airflow-webserver airflow dags trigger vnp46a3_collector_dag \
  --conf '{"year": 2025, "month": 1, "lat_min": 30, "lat_max": 40, "lon_min": 120, "lon_max": 130}'
```

---

### 인터페이스 B: CLI 스크립트 (`scripts/run_vnp46a3_batch.py`)
- **파일**: [scripts/run_vnp46a3_batch.py](../scripts/run_vnp46a3_batch.py)

#### 실행 예시
```bash
# 1) 동아시아 기본 구역 2025년 1월 드라이런 (다운로드 없이 대상 파일 목록 확인)
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_vnp46a3_batch.py \
  --year 2025 --month 1 --dry-run

# 2) 동아시아 기본 구역 2025년 1월 실제 수집 -> raw 스토리지 업로드
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_vnp46a3_batch.py \
  --year 2025 --month 1

# 3) 특정 구역(한국)만 수집
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_vnp46a3_batch.py \
  --year 2025 --month 1 --region korea

# 4) 임의 좌표 범위 지정 (광공해 배치와 동일한 옵션 스타일)
docker compose exec airflow-scheduler python /opt/airflow/scripts/run_vnp46a3_batch.py \
  --year 2025 --month 1 --lat-min 30 --lat-max 40 --lon-min 120 --lon-max 130
```

---

## 4. 환경변수 설정 (`.env`)

NASA Earthdata / LAADS 다운로드 토큰을 발급받아 `.env`의 `NASA_EARTHDATA_TOKEN`에 설정해야 다운로드가 가능합니다.

| 변수명 | 기본값 | 설명 |
| :--- | :--- | :--- |
| `LAADS_API_BASE_URL` | `https://ladsweb.modaps.eosdis.nasa.gov` | LAADS DAAC API v2 베이스 URL |
| `NASA_EARTHDATA_TOKEN` | (필수) | Earthdata / LAADS Bearer 토큰 (`LAADS_API_TOKEN`, `EARTHDATA_TOKEN` 폴백 지원) |
| `VNP46A3_PRODUCT` | `VNP46A3` | 수집 대상 제품명 |
| `VNP46A3_ARCHIVE_SET` | `5200` | Collection 2 Archive Set 번호 |
| `VNP46A3_DEFAULT_YEAR` | `2025` | 기본 수집 연도 |
| `VNP46A3_DEFAULT_MONTH` | (비어있음) | 기본 수집 월 (`1~12`, 비우면 연도 전체) |
| `VNP46A3_LAT_MIN` / `VNP46A3_LAT_MAX` | `20` / `50` | 기본 구역 위도 범위 (동아시아) |
| `VNP46A3_LON_MIN` / `VNP46A3_LON_MAX` | `100` / `150` | 기본 구역 경도 범위 (동아시아) |
| `VNP46A3_RAW_PREFIX` | `viirs` | `raw` 스토리지 저장 prefix |
