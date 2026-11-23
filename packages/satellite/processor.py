"""
Satellite image processor.
Reuses and modularizes preprocessing functions from scripts/fetch_kma_satellite.py.
"""

import math
from datetime import datetime
from PIL import Image, ImageFilter
import numpy as np

# 한반도 영역 (ko) 표준 좌표 바운딩 박스
KO_BOUNDS = {
    "south": 28.0,
    "north": 44.0,
    "west": 120.0,
    "east": 134.0,
}

# 동아시아 영역 (ea) 좌표 바운딩 박스
EA_BOUNDS = {
    "south": 12.0,
    "north": 52.0,
    "west": 105.0,
    "east": 155.0,
}


def process_cloud_mask(raw_img: Image.Image, threshold: int = 125) -> Image.Image:
    """
    적외선(IR 10.5µm) 흑백 영상에서 구름 영역만 반투명 화이트/소프트블루로 추출하고
    지표면/해수면(구름 없는 맑은 하늘) 및 외곽 배경(0)은 투명(Alpha=0)으로 마스킹.
    """
    img_gray = raw_img.convert("L")
    arr = np.array(img_gray, dtype=np.float32)

    h, w = arr.shape
    rgba = np.zeros((h, w, 4), dtype=np.uint8)

    # 구름 색상: 약간의 천문 야간 블루 틴트가 섞인 소프트 화이트 (RGB: 232, 244, 255)
    rgba[..., 0] = 232
    rgba[..., 1] = 244
    rgba[..., 2] = 255

    # 외곽 우주 배경(0) 및 맑은 지표면(<= threshold)은 완전 투명(0)
    cloud_mask = (arr > threshold)

    # 임계값 초과 구름 밀도에 따라 부드러운 알파 채널 비선형 전이 (최대 투명도 230)
    cloud_intensity = np.clip((arr - threshold) / (255.0 - threshold), 0.0, 1.0)
    alpha = (np.power(cloud_intensity, 1.3) * 230.0).astype(np.uint8)
    rgba[..., 3] = np.where(cloud_mask, alpha, 0)

    result = Image.fromarray(rgba, "RGBA")
    # 경계선 블러를 주어 부드럽게 지도와 블렌딩
    result = result.filter(ImageFilter.GaussianBlur(radius=1.2))
    return result


def generate_mock_satellite_image(
    area: str = "ko",
    timestamp: datetime | None = None,
    seed: int | None = None,
) -> Image.Image:
    """
    API 키가 없거나 테스트 시 사용할 시뮬레이션 구름 레이어 생성.
    timestamp 또는 seed를 바탕으로 구름 위치를 미세 변위시켜 프레임 갱신을 육안 및 데이터로 확인 가능.
    """
    w, h = 1024, 1024
    if seed is not None:
        np.random.seed(seed)
    elif timestamp is not None:
        # 시간 기반 시드 & 위상 변위
        t_seed = int(timestamp.timestamp()) // 600
        np.random.seed(t_seed % 1000000)
    else:
        np.random.seed(42)

    phase = (timestamp.minute / 60.0) if timestamp else 0.0
    y, x = np.ogrid[:h, :w]
    cloud_belt = np.sin((x * 0.005 + y * 0.007 + phase) * math.pi) * 0.5 + 0.5
    cloud_blobs = np.sin(x * 0.02 + phase) * np.cos(y * 0.02 - phase) * 0.3

    combined = np.clip(cloud_belt * 0.7 + cloud_blobs * 0.3, 0.0, 1.0)
    raw_gray = (combined * 255).astype(np.uint8)
    raw_img = Image.fromarray(raw_gray, "L").filter(ImageFilter.GaussianBlur(radius=30))

    return process_cloud_mask(raw_img, threshold=110)
