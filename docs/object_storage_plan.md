# 오브젝트 스토리지 도입 및 전환 구현 계획

Starlight Stay 백엔드(`bright_accommodate_sever`)의 이미지·타일·메타데이터 저장 및 서빙을 로컬 파일시스템(`local_storage/`)에서 **S3 호환 오브젝트 스토리지**로 전환하기 위한 구현 계획입니다.

---

## 1. 목표 아키텍처

> **핵심 전략**: Python `boto3` 기반 S3 호환 인터페이스로 저장소를 추상화하고, 환경변수 전환만으로 **로컬 개발(`MinIO`) → 운영 서빙(`Cloudflare R2`)**을 코드 수정 없이 연결합니다.

```text
[Airflow DAGs] ──(boto3 / S3 API)──▶ [Object Storage: MinIO (로컬) / Cloudflare R2 (운영)]
                                          ├── starlight-raw     (Private: 원천 — lightpollution, viirs, cloud)
                                          ├── starlight-public  (Public: 서비스 — lightpollution, viirs, cloud, stays)
                                          └── starlight-private (Private: 비공개 내부 자산)
                                                   │
[React Frontend] ◀──(HTTPS/CDN 직접 서빙)───────────┘
[FastAPI Server] ──(메타/숙소 API 응답 및 URL 안내)──▶ [React Frontend]
```

- **이미지/타일 서빙 부하 분리**: 정적 이미지·타일은 오브젝트 스토리지(운영 시 R2 커스텀 도메인 + Cloudflare CDN)에서 직접 서빙합니다.
- **FastAPI 역할 집중**: `/api/layers/config`, `/api/satellite/meta`, `/api/stays/nearby` 등 API 및 메타데이터 응답에 집중합니다.

---

## 2. 버킷 및 키(Prefix) 구조

로컬 파일시스템(`/data`)과 S3/MinIO 3개 버킷(`starlight-raw`, `starlight-public`, `starlight-private`)을 동일한 계층 구조로 매핑합니다.

```text
/data (또는 S3/MinIO 3개 버킷)
├── raw/ (starlight-raw — 원천)
│   ├── lightpollution/         # world{yyyy}.png
│   ├── viirs/                  # {yyyy}/VNP46A3....h5, manifests/...
│   └── cloud/
│       └── {yyyymmdd}/
│           └── {hhmi24}.png    # 예: 20261205/0350.png
├── public/ (starlight-public — 서비스)
│   ├── lightpollution/
│   │   ├── {yyyy}_tile_{xxx}_{yyy}.png
│   │   └── tiles_manifest.json
│   ├── viirs/
│   │   └── {yyyymm}_tile_{xxx}_{yyy}.png
│   ├── cloud/
│   │   ├── {yyyymmdd}/
│   │   │   └── {hhmi24}.png    # 타일 확장 시 {hhmi24}_tile_{xxx}_{yyy}.png
│   │   ├── manifests/{yyyymmdd}.json
│   │   └── latest_meta.json
│   └── stays/
│       └── bortle5_stays_100.json
└── private/ (starlight-private — 비공개 내부 자산)
```

| 버킷 | 접근 권한 | 주요 오브젝트 키 예시 | 용도 |
| :--- | :--- | :--- | :--- |
| `starlight-raw` | **Private** (Airflow 전용) | `lightpollution/world2025.png`<br>`viirs/2025/VNP46A3...h5`<br>`cloud/20261205/0350.png` | 원천 광공해 래스터, VIIRS HDF5, 위성 구름 원본 |
| `starlight-public` | **Public Read** (익명 읽기) | `lightpollution/2025_tile_35_120.png`, `lightpollution/tiles_manifest.json`<br>`viirs/202501_tile_030_120.png`<br>`cloud/20261205/0350.png` (`0350_tile_xxx_yyy.png`)<br>`cloud/manifests/20261205.json`, `cloud/latest_meta.json`<br>`test/cloud/...`<br>`stays/bortle5_stays_100.json` | 프론트엔드 지도 오버레이 및 정제 데이터 |
| `starlight-private` | **Private** (백엔드/내부 전용) | 내부 분석 결과, 비공개 리포트 등 | 외부 비공개 서비스 자산 |

---

## 3. 캐싱 및 수명주기(Lifecycle) 정책

- **Cache-Control 헤더 차등 적용** (업로드 시 `Metadata` / `CacheControl` 지정):
  - **불변 파일** (`cloud/*/*.png`, `lightpollution/*_tile_*.png`, `viirs/*.png`): `public, max-age=31536000, immutable`
  - **주기적 갱신 파일** (`latest_meta.json`, 당일 `manifests/*.json`, `bortle5_stays_100.json`): `public, max-age=60`
- **수명주기(Lifecycle) 만료 규칙** (운영 R2 적용 권장):
  - `starlight-raw/cloud/`: 7~14일 경과 시 자동 삭제
  - `starlight-public/cloud/`: 30일 경과 시 자동 삭제 (보관 정책에 따라 조정)

---

## 4. 환경변수 설계

로컬(MinIO)과 운영(Cloudflare R2) 간 전환에 사용하는 공통 환경변수입니다.

```env
STORAGE_BACKEND=s3                      # local | s3
S3_ENDPOINT_URL=http://minio:9000       # 운영 R2: https://<ACCOUNT_ID>.r2.cloudflarestorage.com
S3_REGION=us-east-1                     # 운영 R2: auto
S3_ACCESS_KEY_ID=<S3_ACCESS_KEY_ID>
S3_SECRET_ACCESS_KEY=<S3_SECRET_ACCESS_KEY>
S3_RAW_BUCKET=starlight-raw
S3_PUBLIC_BUCKET=starlight-public
S3_PRIVATE_BUCKET=starlight-private
S3_PUBLIC_BASE_URL=http://localhost:9000/starlight-public  # 운영 R2: https://cdn.example.com
```

---

## 5. 단계별 구현 계획

### Phase 1. 로컬 MinIO 인프라 구성 (완료)
- [docker-compose.yml](../docker-compose.yml)에 `minio` 및 버킷 자동 초기화 컨테이너 `minio-init` 추가
  - API: `http://localhost:9000`, 웹 콘솔: `http://localhost:9001`
  - `starlight-raw`(비공개), `starlight-public`(공개 읽기), `starlight-private`(비공개) 버킷 자동 생성 및 CORS 활성화
- [.env.example](../.env.example)에 MinIO / S3 환경변수 항목 추가

### Phase 2. 공용 스토리지 추상화 계층 구현 (`packages/storage/`)
- `boto3` 기반 `ObjectStorageClient` 구현 (업로드, 다운로드, JSON 읽기/쓰기, `ContentType` 및 `CacheControl` 자동 지정)
- `STORAGE_BACKEND=local`과 `STORAGE_BACKEND=s3`를 동일한 인터페이스로 전환 가능하도록 추상화
- `packages/satellite/storage.py`의 멱등성·매니페스트 정렬·`latest_meta.json` 포인터 회귀 방지 로직 유지

### Phase 3. 파이프라인 및 FastAPI 연동 전환
- **Airflow DAG / 패키지**:
  - `satellite`: 원본(`starlight-raw`) 및 정제 프레임·매니페스트·`latest_meta.json`(`starlight-public`) S3 업로드
  - `light_pollution`: `starlight-raw`에서 원본 래스터/H5 다운로드 후 타일 및 오버레이를 `starlight-public`에 업로드
  - `stays`: `bortle5_stays_100.json`을 `starlight-public`에 업로드
- **FastAPI (`app/main.py`)**:
  - `/api/layers/config` 및 메타데이터 응답의 이미지 경로가 `S3_PUBLIC_BASE_URL` 기준 공개 URL을 가리키도록 반영
  - `/api/stays/nearby`가 S3(또는 로컬 캐시)에서 최신 `bortle5_stays_100.json`을 조회하도록 개선
- **테스트 보강**: MinIO(또는 모킹) 대상 업로드/조회/포인터 보호 단위·통합 테스트 추가

### Phase 4. Cloudflare R2 운영 전환
- Cloudflare R2 버킷(`starlight-raw`, `starlight-public`, `starlight-private`) 생성 및 커스텀 도메인 연결
- CORS 정책(프론트엔드 도메인 허용) 및 위성 프레임 Lifecycle 만료 규칙 설정
- 운영 `.env`에 R2 엔드포인트·액세스 키·공개 도메인(`S3_PUBLIC_BASE_URL`)만 교체하여 배포
