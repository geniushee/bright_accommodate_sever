-- ============================================================================
-- Stays Metadata & Bortle/Spatial Composite Indexes (002_stays_metadata_and_spatial_bortle_idx.sql)
-- Adds TourAPI listing metadata, Naver Place ID, and Bortle ASC + (lat, lon) indexes
-- for map viewport search and Bortle-ordered listing.
-- ============================================================================

ALTER TABLE stays
    ADD COLUMN IF NOT EXISTS addr2          TEXT,
    ADD COLUMN IF NOT EXISTS tel            VARCHAR(64),
    ADD COLUMN IF NOT EXISTS first_image    TEXT,
    ADD COLUMN IF NOT EXISTS area_code      VARCHAR(16),
    ADD COLUMN IF NOT EXISTS sigungu_code   VARCHAR(16),
    ADD COLUMN IF NOT EXISTS bortle_name    VARCHAR(64),
    ADD COLUMN IF NOT EXISTS naver_place_id VARCHAR(64);

-- 1) Bortle 오름차순 + 세부 광공해(lp_value) + 좌표 복합 인덱스
CREATE INDEX IF NOT EXISTS idx_stays_bortle_asc_lp_coords
    ON stays (bortle ASC NULLS LAST, lp_value ASC NULLS LAST, lat, lon);

-- 2) 지도 Viewport(BBox) 위치 조회 + Bortle 오름차순 복합 인덱스
CREATE INDEX IF NOT EXISTS idx_stays_coords_bortle
    ON stays (lat, lon, bortle ASC NULLS LAST, lp_value ASC NULLS LAST);
