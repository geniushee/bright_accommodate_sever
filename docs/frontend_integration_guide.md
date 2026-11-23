# Starlight Stay 프론트엔드 연동 가이드

`bright_accommodate_sever`의 위성 영상 서빙 API(FastAPI)와 프론트엔드(`bright_accommodate`)를 연동할 때 참고할 수 있는 가이드입니다.

---

## 1. 환경변수 설정 (`.env`)

프론트엔드 루트의 `.env` 파일에 다음 환경변수를 추가합니다:

```env
# 위성 영상 FastAPI 서빙 주소
VITE_SATELLITE_API_BASE_URL=http://localhost:8000

# 메타데이터 경로 (테스트 검증: /storage/test/satellite/latest_meta.json, 운영: /storage/satellite/latest_meta.json)
VITE_SATELLITE_META_PATH=/storage/test/satellite/latest_meta.json
```

---

## 2. 컴포넌트 연동 예시

### (1) `src/App.tsx`
메타데이터를 조회하여 구름 이미지의 절대 URL과 바운딩 박스를 구성하고 자식 컴포넌트에 전달합니다:

```tsx
const apiBaseUrl = (import.meta.env.VITE_SATELLITE_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
const satelliteMetaPath = import.meta.env.VITE_SATELLITE_META_PATH || "/storage/test/satellite/latest_meta.json";

const [cloudImageUrl, setCloudImageUrl] = useState<string>("/assets/satellite/latest_cloud.png");
const [cloudBounds, setCloudBounds] = useState<{ south: number; north: number; west: number; east: number } | undefined>(undefined);
const [cloudObsTime, setCloudObsTime] = useState<string>("");
const [isMockCloud, setIsMockCloud] = useState<boolean>(false);

const fetchSatelliteMeta = useCallback(async () => {
  try {
    const targetUrl = satelliteMetaPath.startsWith("http")
      ? satelliteMetaPath
      : `${apiBaseUrl}${satelliteMetaPath.startsWith("/") ? "" : "/"}${satelliteMetaPath}`;

    const res = await fetch(targetUrl);
    if (!res.ok) throw new Error(`Status ${res.status}`);
    const data = await res.json();

    if (data.imagePath) {
      const fullImgUrl = data.imagePath.startsWith("http")
        ? data.imagePath
        : `${apiBaseUrl}${data.imagePath.startsWith("/") ? "" : "/"}${data.imagePath}`;
      setCloudImageUrl(fullImgUrl);
    }
    if (data.bounds) setCloudBounds(data.bounds);
    if (data.observedAt) setCloudObsTime(data.observedAt);
    setIsMockCloud(!!data.isMock);
  } catch (err) {
    console.warn("FastAPI 위성 메타데이터 조회 대기 중:", err);
  }
}, [apiBaseUrl, satelliteMetaPath]);

useEffect(() => {
  fetchSatelliteMeta();
}, [fetchSatelliteMeta]);
```

### (2) `src/components/Map/NaverMap.tsx`
`cloudImageUrl`과 `cloudBounds` prop을 받아 `SingleGroundOverlayLayer.setUrl()`을 호출해 지도 재생성 없이 지상 오버레이만 갱신합니다:

```tsx
useEffect(() => {
  const hub = getLayerHub();
  const cloudLayer = hub.getLayer("cloud") as SingleGroundOverlayLayer | undefined;
  if (cloudLayer && cloudImageUrl) {
    cloudLayer.setUrl(cloudImageUrl, cloudBounds);
  }
}, [cloudImageUrl, cloudBounds, getLayerHub]);
```

### (3) `src/components/Map/MapControls.tsx`
`isMockCloud`가 `true`일 때 화면에 `테스트 자료` 배지를 표시하고, 새로고침 버튼(`onRefreshCloud`)을 연결할 수 있습니다.
