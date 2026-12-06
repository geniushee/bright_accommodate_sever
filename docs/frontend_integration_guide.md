# Starlight Stay 프론트엔드 연동 가이드

`bright_accommodate_sever` (FastAPI + PostgreSQL + MinIO/R2)와 프론트엔드(`bright_accommodate`)를 연동할 때 참고하는 가이드입니다.  
전체 엔드포인트·파라미터·응답 스키마·TypeScript 타입은 **[API 인터페이스 명세서](./api_interface.md)**를 기준으로 작업합니다.

---

## 1. 환경변수 설정 (`.env`)

프론트엔드 루트의 `.env` 파일에 API 서버 주소를 설정합니다:

```env
# FastAPI 백엔드 주소 (로컬 개발 기본값)
VITE_API_BASE_URL=http://localhost:8000
```

> 이미지 URL(`tile.url`)은 API가 `S3_PUBLIC_BASE_URL`(로컬 `http://localhost:9000/starlight-public`, 운영 Cloudflare R2 도메인)을 합성해 절대 URL로 내려주므로 프론트엔드에서 별도 경로 조합이 필요 없습니다.

---

## 2. 지도 레이어별 연동 패턴

### (1) 지도 Viewport 기준 타일 조회 (광공해 / NASA VIIRS / 최신 구름)

지도가 이동(`idle` / `bounds_changed` 디바운스 200~300ms)될 때 현재 Viewport의 `south`, `north`, `west`, `east`를 쿼리로 전달하면 화면에 필요한 타일만 받아 오버레이할 수 있습니다.

```ts
const API_BASE = (import.meta.env.VITE_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export async function fetchViirsTiles(bounds: { south: number; north: number; west: number; east: number }) {
  const qs = new URLSearchParams({
    south: String(bounds.south),
    north: String(bounds.north),
    west: String(bounds.west),
    east: String(bounds.east),
  });
  const res = await fetch(`${API_BASE}/api/assets/viirs/latest?${qs}`);
  if (!res.ok) throw new Error(`VIIRS fetch failed: ${res.status}`);
  return res.json(); // ViirsLatestResponse
}

export async function fetchLatestSatelliteTiles(bounds: { south: number; north: number; west: number; east: number }) {
  const qs = new URLSearchParams({
    area: "ea",
    south: String(bounds.south),
    north: String(bounds.north),
    west: String(bounds.west),
    east: String(bounds.east),
  });
  const res = await fetch(`${API_BASE}/api/assets/satellite/latest?${qs}`);
  if (!res.ok) throw new Error(`Satellite fetch failed: ${res.status}`);
  return res.json(); // SatelliteLatestResponse
}
```

### (2) 구름 타임랩스 재생 (`GET /api/assets/satellite/frames`)

최근 3~6시간 구간의 10분 단위 프레임을 한 번에 조회한 뒤, 슬라이더/재생 버튼으로 `frames[index].tiles`를 교체합니다.

```ts
export async function fetchSatelliteTimelapse(
  fromIso: string,
  toIso: string,
  bounds: { south: number; north: number; west: number; east: number },
) {
  const qs = new URLSearchParams({
    from: fromIso,
    to: toIso,
    area: "ea",
    limit: "36",
    south: String(bounds.south),
    north: String(bounds.north),
    west: String(bounds.west),
    east: String(bounds.east),
  });
  const res = await fetch(`${API_BASE}/api/assets/satellite/frames?${qs}`);
  if (!res.ok) throw new Error(`Satellite frames fetch failed: ${res.status}`);
  return res.json(); // SatelliteFramesResponse
}
```

### (3) 인근 청정 숙소 조회 (`GET /api/stays/nearby`)

```ts
export async function fetchNearbyStays(lat: number, lon: number, maxBortle = 5, limit = 10) {
  const qs = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
    max_bortle: String(maxBortle),
    limit: String(limit),
  });
  const res = await fetch(`${API_BASE}/api/stays/nearby?${qs}`);
  if (!res.ok) throw new Error(`Stays fetch failed: ${res.status}`);
  return res.json(); // StayItem[]
}
```

---

## 3. 프론트엔드 구현 체크리스트

- **오버레이 렌더링**: 각 타일은 Web Mercator 투영된 `10°×10°` RGBA PNG이므로 `tile.bounds` (`south`, `north`, `west`, `east`) 그대로 GroundOverlay에 배치하면 됩니다.
- **타일 키 기반 디핑(Diffing)**: `tile.assetKey`를 키로 기존 GroundOverlay를 재사용하고, 화면 밖으로 나간 타일만 제거하면 깜빡임 없이 부드럽게 전환됩니다.
- **상태 배지**:
  - 구름 레이어: `observedAt`을 KST(`Asia/Seoul`)로 포맷해 표시하고 `cloudCoveragePct`(%)를 함께 노출할 수 있습니다.
  - 광공해 레이어: `GET /api/assets/light-pollution/tiles`가 `404`를 반환하면 아직 배치가 적재되지 않은 상태이므로 VIIRS 레이어 또는 안내 메시지로 폴백 처리하세요.
