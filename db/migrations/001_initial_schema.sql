-- ============================================================================
-- Starlight Stay Service Database Initial Schema (001_initial_schema.sql)
-- Matches docs/image_metadata_rdb_design.md ERD (10 tables)
-- ============================================================================

-- 1. Image Dataset / Batch Lineage
CREATE TABLE IF NOT EXISTS image_datasets (
    id              BIGSERIAL PRIMARY KEY,
    layer_type      VARCHAR(32) NOT NULL CHECK (layer_type IN ('LIGHT_POLLUTION', 'NASA_VIIRS', 'SATELLITE_CLOUD')),
    namespace       VARCHAR(32) NOT NULL DEFAULT 'production',
    reference_year  INTEGER,
    source_name     VARCHAR(64) NOT NULL,
    source_url      TEXT,
    raw_object_key  TEXT,
    ppd             DOUBLE PRECISION,
    tile_size_deg   INTEGER,
    is_active       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_image_datasets_active
    ON image_datasets (layer_type, namespace, is_active, reference_year DESC);

-- 2. Common Geo-referenced Map Image Assets
CREATE TABLE IF NOT EXISTS map_image_assets (
    id              BIGSERIAL PRIMARY KEY,
    dataset_id      BIGINT NOT NULL REFERENCES image_datasets(id) ON DELETE CASCADE,
    layer_type      VARCHAR(32) NOT NULL CHECK (layer_type IN ('LIGHT_POLLUTION', 'NASA_VIIRS', 'SATELLITE_CLOUD')),
    asset_key       VARCHAR(128) NOT NULL,
    has_data        BOOLEAN NOT NULL DEFAULT TRUE,
    object_key      TEXT,
    raw_object_key  TEXT,
    south           DOUBLE PRECISION NOT NULL,
    north           DOUBLE PRECISION NOT NULL,
    west            DOUBLE PRECISION NOT NULL,
    east            DOUBLE PRECISION NOT NULL,
    width           INTEGER,
    height          INTEGER,
    size_bytes      BIGINT,
    content_type    VARCHAR(64) NOT NULL DEFAULT 'image/png',
    etag            VARCHAR(128),
    observed_at     TIMESTAMPTZ,
    is_mock         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_assets_dataset_key UNIQUE (dataset_id, asset_key),
    CONSTRAINT chk_assets_bounds CHECK (south <= north AND west <= east)
);

CREATE INDEX IF NOT EXISTS idx_assets_layer_bbox
    ON map_image_assets (layer_type, dataset_id, has_data, south, north, west, east);

CREATE INDEX IF NOT EXISTS idx_assets_layer_observed
    ON map_image_assets (layer_type, observed_at DESC);

-- 3. Light Pollution Tile Extension (1:1)
CREATE TABLE IF NOT EXISTS lp_tile_metrics (
    asset_id         BIGINT PRIMARY KEY REFERENCES map_image_assets(id) ON DELETE CASCADE,
    tile_key         VARCHAR(32) NOT NULL,
    grid_lat         INTEGER NOT NULL,
    grid_lon         INTEGER NOT NULL,
    min_bortle       SMALLINT CHECK (min_bortle BETWEEN 1 AND 9),
    max_bortle       SMALLINT CHECK (max_bortle BETWEEN 1 AND 9),
    avg_bortle       REAL,
    dark_sky_ratio   REAL CHECK (dark_sky_ratio >= 0.0 AND dark_sky_ratio <= 1.0),
    dark_category    VARCHAR(16) CHECK (dark_category IN ('EXCELLENT', 'GOOD', 'MODERATE', 'URBAN')),
    bortle_histogram JSONB
);

CREATE INDEX IF NOT EXISTS idx_lp_metrics_bortle
    ON lp_tile_metrics (dark_category, min_bortle, dark_sky_ratio DESC);

-- 4. NASA VIIRS Overlay Extension (1:1)
CREATE TABLE IF NOT EXISTS viirs_overlay_metrics (
    asset_id         BIGINT PRIMARY KEY REFERENCES map_image_assets(id) ON DELETE CASCADE,
    product_code     VARCHAR(32) NOT NULL,
    granule_id       VARCHAR(128) NOT NULL,
    composite_type   VARCHAR(64),
    mean_radiance    REAL,
    p95_radiance     REAL,
    glow_pixel_ratio REAL CHECK (glow_pixel_ratio >= 0.0 AND glow_pixel_ratio <= 1.0)
);

-- 5. Satellite Cloud Frame Extension (1:1)
CREATE TABLE IF NOT EXISTS satellite_cloud_metrics (
    asset_id             BIGINT PRIMARY KEY REFERENCES map_image_assets(id) ON DELETE CASCADE,
    satellite_name       VARCHAR(32) NOT NULL,
    channel              VARCHAR(32) NOT NULL,
    area_code            VARCHAR(16) NOT NULL,
    cloud_coverage_pct   REAL CHECK (cloud_coverage_pct >= 0.0 AND cloud_coverage_pct <= 100.0),
    clear_sky_ratio      REAL CHECK (clear_sky_ratio >= 0.0 AND clear_sky_ratio <= 1.0),
    regional_cloud_stats JSONB
);

CREATE INDEX IF NOT EXISTS idx_sat_metrics_clear
    ON satellite_cloud_metrics (area_code, clear_sky_ratio DESC);

-- 6. Stays (Fully decoupled from map image assets; holds evaluation score + year)
CREATE TABLE IF NOT EXISTS stays (
    id                  BIGSERIAL PRIMARY KEY,
    external_content_id VARCHAR(64) NOT NULL UNIQUE,
    title               VARCHAR(255) NOT NULL,
    addr1               TEXT,
    lat                 DOUBLE PRECISION NOT NULL,
    lon                 DOUBLE PRECISION NOT NULL,
    region_tag          VARCHAR(64),
    lp_eval_year        INTEGER,
    lp_value            SMALLINT CHECK (lp_value BETWEEN 0 AND 15),
    bortle              SMALLINT CHECK (bortle BETWEEN 1 AND 9),
    sky_score           REAL CHECK (sky_score >= 0.0 AND sky_score <= 100.0),
    evaluated_at        TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_stays_eval_bortle
    ON stays (lp_eval_year, bortle, sky_score DESC);

CREATE INDEX IF NOT EXISTS idx_stays_bortle_coords
    ON stays (bortle, lat, lon);

-- 7. Stay Reviews
CREATE TABLE IF NOT EXISTS stay_reviews (
    id                          BIGSERIAL PRIMARY KEY,
    stay_id                     BIGINT NOT NULL REFERENCES stays(id) ON DELETE CASCADE,
    rating                      SMALLINT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    sky_clarity_score           SMALLINT CHECK (sky_clarity_score BETWEEN 1 AND 5),
    visited_at                  TIMESTAMPTZ,
    cloud_coverage_pct_snapshot REAL CHECK (cloud_coverage_pct_snapshot >= 0.0 AND cloud_coverage_pct_snapshot <= 100.0),
    content                     TEXT,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_stay_reviews_stay_id
    ON stay_reviews (stay_id, created_at DESC);

-- 8. Observation Logs (Blog-style posts with optional stay + time window)
CREATE TABLE IF NOT EXISTS observation_logs (
    id                      BIGSERIAL PRIMARY KEY,
    stay_id                 BIGINT REFERENCES stays(id) ON DELETE SET NULL,
    title                   VARCHAR(255) NOT NULL,
    content                 TEXT NOT NULL DEFAULT '',
    tags                    JSONB NOT NULL DEFAULT '[]'::jsonb,
    equipment_info          VARCHAR(255),
    status                  VARCHAR(16) NOT NULL DEFAULT 'PUBLISHED' CHECK (status IN ('DRAFT', 'PUBLISHED')),
    location_name           VARCHAR(255) NOT NULL,
    lat                     DOUBLE PRECISION NOT NULL,
    lon                     DOUBLE PRECISION NOT NULL,
    region_tag              VARCHAR(64),
    observed_start_at       TIMESTAMPTZ NOT NULL,
    observed_end_at         TIMESTAMPTZ NOT NULL,
    sky_clarity_score       SMALLINT CHECK (sky_clarity_score BETWEEN 1 AND 5),
    bortle_snapshot         SMALLINT CHECK (bortle_snapshot BETWEEN 1 AND 9),
    avg_cloud_coverage_pct  REAL CHECK (avg_cloud_coverage_pct >= 0.0 AND avg_cloud_coverage_pct <= 100.0),
    min_cloud_coverage_pct  REAL CHECK (min_cloud_coverage_pct >= 0.0 AND min_cloud_coverage_pct <= 100.0),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_obs_logs_window CHECK (observed_end_at >= observed_start_at)
);

CREATE INDEX IF NOT EXISTS idx_obs_logs_window
    ON observation_logs (status, observed_start_at DESC, observed_end_at);

CREATE INDEX IF NOT EXISTS idx_obs_logs_coords
    ON observation_logs (lat, lon);

CREATE INDEX IF NOT EXISTS idx_obs_logs_stay_id
    ON observation_logs (stay_id);

-- 9. Observation Log Uploaded Media (1:N)
CREATE TABLE IF NOT EXISTS observation_log_media (
    id                 BIGSERIAL PRIMARY KEY,
    observation_log_id BIGINT NOT NULL REFERENCES observation_logs(id) ON DELETE CASCADE,
    object_key         TEXT NOT NULL,
    caption            VARCHAR(255),
    sort_order         INTEGER NOT NULL DEFAULT 0,
    is_cover           BOOLEAN NOT NULL DEFAULT FALSE,
    width              INTEGER,
    height             INTEGER,
    size_bytes         BIGINT,
    content_type       VARCHAR(64) NOT NULL DEFAULT 'image/webp',
    taken_at           TIMESTAMPTZ,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_obs_media_log_order
    ON observation_log_media (observation_log_id, sort_order);

-- 10. Observation Log <-> Satellite Cloud Frames Range Link (N:M)
CREATE TABLE IF NOT EXISTS observation_log_cloud_assets (
    observation_log_id BIGINT NOT NULL REFERENCES observation_logs(id) ON DELETE CASCADE,
    satellite_asset_id BIGINT NOT NULL REFERENCES map_image_assets(id) ON DELETE CASCADE,
    display_order      INTEGER NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (observation_log_id, satellite_asset_id)
);
