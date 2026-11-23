# Starlight Stay 위성 영상 수집·서빙 서비스 (bright_accommodate_sever)

Starlight Stay 프로젝트의 기상청 천리안 2A호(GK2A) 적외선 구름 위성 영상 수집 파이프라인(Airflow) 및 서빙 API(FastAPI) 백엔드입니다.

---

## 1. 디렉터리 및 저장 구조

```text
bright_accommodate_sever/
├── docker-compose.yml          # Airflow(LocalExecutor) + PostgreSQL + FastAPI 통합 Compose
├── .env.example / .env         # 환경설정 파일
├── local_storage/              # 로컬 공유 저장소 (Airflow: rw, FastAPI: public만 ro)
│   ├── raw/                    # 원본 위성 영상 보관 (FastAPI 공개 제외)
│   │   └── satellite/YYYY/MM/DD/HHMM.png
│   └── public/                 # FastAPI /storage 로 서빙되는 정제 데이터
│       ├── satellite/          # 운영 실시간 위성 데이터
│       │   ├── frames/YYYY/MM/DD/HHMM.png
│       │   ├── manifests/YYYY/MM/DD.json
│       │   └── latest_meta.json
│       └── test/satellite/     # 테스트/시뮬레이션 데이터 (초기 검증용)
│           ├── frames/YYYY/MM/DD/HHMM.png
│           ├── manifests/YYYY/MM/DD.json
│           └── latest_meta.json
├── airflow/
│   └── dags/
│       ├── satellite_test_dag.py       # 수동 실행용 가상 영상 테스트 DAG
│       └── satellite_collector_dag.py  # 10분 주기 실시간 기상청 위성 수집 DAG
├── app/                        # FastAPI 서빙 애플리케이션
│   ├── main.py
│   ├── requirements.txt
│   └── Dockerfile
├── packages/satellite/         # 공용 위성 영상 처리 및 저장 라이브러리
│   ├── processor.py            # 천리안 2A 구름 마스킹 및 가상 시뮬레이션 영상 생성
│   ├── storage.py              # 원자적 파일 교체(.tmp), 매니페스트 정렬·중복제거, 포인터 보호
│   ├── collector.py            # 프레임 생성/수집과 게시 분리 모듈
│   └── kma_client.py           # 기상청 OpenAPI / 리포지토리 연동 클라이언트
└── scripts/
    ├── run_test_pipeline.py    # Airflow 없이 즉시 실행 가능한 로컬 파이프라인 러너
    └── verify_e2e.py           # E2E 전체 무결성/멱등성/HTTP 200 검증 스크립트
```

### 시간 및 메타데이터 규칙
- 모든 경로 및 메타데이터 시각은 **UTC**로 통일 (`YYYY-MM-DDTHH:MM:SSZ`, 파일명 `HHMM.png`).
- 예: 한국시간 11월 23일 22:40 관측 → `2026-11-23T13:40:00Z` 및 `1340.png`.
- `latest_meta.json` 형식:
  ```json
  {
    "observedAt": "2026-11-23T13:40:00Z",
    "imagePath": "/storage/test/satellite/frames/2026/11/23/1340.png",
    "bounds": { "south": 28.0, "north": 44.0, "west": 120.0, "east": 134.0 },
    "isMock": true,
    "updatedAt": "2026-11-23T14:13:14Z"
  }
  ```
- **원자적 저장**: 파일 기록 중 손상을 방지하기 위해 동일 디렉터리의 임시 파일(`.tmp.{pid}`)에 작성 후 `os.replace`로 최종 교체합니다.
- **포인터 보호**: 과거 프레임이 지연 도착하거나 재수집되어도 `latest_meta.json`의 최신 관측시각 포인터가 과거로 회귀하지 않습니다.
- **날짜별 매니페스트**: 관측시각 기준 중복을 자동 제거하고 시간순(오름차순)으로 정렬하여 저장합니다.

---

## 2. 환경변수 설정

루트 디렉터리의 `.env.example`을 복사하여 `.env`를 구성합니다.

```bash
cp .env.example .env
```

`.env` 내용 예시:
```env
# PostgreSQL 설정
POSTGRES_USER=airflow
POSTGRES_PASSWORD=airflow
POSTGRES_DB=airflow

# Airflow 관리자 계정
AIRFLOW_ADMIN_USERNAME=admin
AIRFLOW_ADMIN_PASSWORD=admin

# FastAPI 설정
FASTAPI_PORT=8000
CORS_ORIGINS=http://localhost:5173,http://localhost:3000,*
API_BASE_URL=http://localhost:8000

# 기상청 API 키 (초기 테스트 모드에서는 비워두어도 무방)
KMA_SERVICE_KEY=
```

---

## 3. Docker Compose 실행 순서

Docker Desktop 및 Docker Daemon이 활성화된 환경에서 아래 명령어를 실행합니다.

```bash
# 1. 컨테이너 빌드 및 백그라운드 기동 (PostgreSQL, Airflow-Init, Webserver, Scheduler, FastAPI)
docker compose up -d --build

# 2. 실행 상태 확인
docker compose ps

# 3. 서비스 접속
# - Airflow 웹 UI: http://localhost:8080 (계정: admin / admin)
# - FastAPI 상태 확인: http://localhost:8000/health
# - 정적 파일 서빙: http://localhost:8000/storage/test/satellite/latest_meta.json
```

---

## 4. 테스트 DAG 실행 방법

### 방법 A: Airflow 웹 UI 또는 CLI에서 실행
1. `http://localhost:8080` 접속 후 로그인.
2. `satellite_test_dag`를 활성화(Unpause)하고 우측 상단의 **Trigger DAG** 버튼 클릭.
3. 특정 관측시각을 테스트하려면 Trigger with config에서 아래 JSON을 전달할 수 있습니다:
   ```json
   { "test_time": "2026-11-23T13:40:00Z" }
   ```
4. CLI를 사용하는 경우:
   ```bash
   docker compose exec airflow-webserver airflow dags trigger satellite_test_dag
   ```

### 방법 B: Airflow 없이 로컬에서 파이프라인 즉시 실행 (테스트용)
Docker 실행이 제한된 환경이나 로컬 개발 시 `uv run`으로 동일한 로직을 즉시 실행할 수 있습니다:
```bash
uv run --with pillow --with numpy python scripts/run_test_pipeline.py --time "2026-11-23T13:40:00Z"
```

---

## 5. 로컬 React 프론트엔드 연결 방법

1. 프론트엔드 프로젝트 폴더(`D:\bright_accommodate`)의 `.env` 파일에 아래 설정을 확인/추가합니다:
   ```env
   # 위성 서빙 FastAPI 주소
   VITE_SATELLITE_API_BASE_URL=http://localhost:8000

   # 테스트 모드 메타데이터 경로 (기본값)
   VITE_SATELLITE_META_PATH=/storage/test/satellite/latest_meta.json
   ```
2. FastAPI 서버를 기동합니다:
   ```bash
   # 로컬에서 직접 기동할 경우
   uv run --with fastapi --with uvicorn --with pillow python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
3. 프론트엔드 개발 서버를 시작합니다:
   ```bash
   cd D:\bright_accommodate
   npm run dev
   ```
4. 브라우저에서 `http://localhost:5173` 접속 시:
   - 우측 상단 컨트롤러의 **실시간 구름 (천리안 2A)** 항목 옆에 `테스트 자료` 배지가 표시됩니다.
   - 관측 시각과 함께 FastAPI에서 전달받은 시뮬레이션 구름 레이어가 네이버 지도 위에 반투명하게 중첩됩니다.
   - 새로운 테스트 프레임을 생성한 뒤 컨트롤러의 `새로고침` 버튼을 누르면 새로운 관측시각과 프레임이 즉시 반영됩니다.

---

## 6. 전체 검증 실행 스크립트

파이프라인 생성, 원자적 쓰기, 멱등성(재실행 중복 방지), 포인터 보호, FastAPI HTTP 200 응답, DAG 구문 무결성을 한 번에 검증합니다:

```bash
uv run --with pillow --with numpy --with fastapi --with httpx python scripts/verify_e2e.py
```
