"""
SQLAlchemy 1.4 / 2.0 dual-compatible ORM models matching
docs/image_metadata_rdb_design.md (10 tables).
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from .database import Base


class ImageDataset(Base):
    __tablename__ = "image_datasets"
    __table_args__ = (
        CheckConstraint(
            "layer_type IN ('LIGHT_POLLUTION', 'NASA_VIIRS', 'SATELLITE_CLOUD')",
            name="chk_image_datasets_layer_type",
        ),
        Index(
            "idx_image_datasets_active",
            "layer_type",
            "namespace",
            "is_active",
            "reference_year",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    layer_type = Column(String(32), nullable=False)
    namespace = Column(String(32), nullable=False, default="production")
    reference_year = Column(Integer, nullable=True)
    source_name = Column(String(64), nullable=False)
    source_url = Column(Text, nullable=True)
    raw_object_key = Column(Text, nullable=True)
    ppd = Column(Float, nullable=True)
    tile_size_deg = Column(Integer, nullable=True)
    is_active = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    assets = relationship("MapImageAsset", back_populates="dataset", cascade="all, delete-orphan")


class MapImageAsset(Base):
    __tablename__ = "map_image_assets"
    __table_args__ = (
        UniqueConstraint("dataset_id", "asset_key", name="uq_assets_dataset_key"),
        CheckConstraint(
            "layer_type IN ('LIGHT_POLLUTION', 'NASA_VIIRS', 'SATELLITE_CLOUD')",
            name="chk_assets_layer_type",
        ),
        CheckConstraint("south <= north AND west <= east", name="chk_assets_bounds"),
        Index(
            "idx_assets_layer_bbox",
            "layer_type",
            "dataset_id",
            "has_data",
            "south",
            "north",
            "west",
            "east",
        ),
        Index("idx_assets_layer_observed", "layer_type", "observed_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    dataset_id = Column(BigInteger, ForeignKey("image_datasets.id", ondelete="CASCADE"), nullable=False)
    layer_type = Column(String(32), nullable=False)
    asset_key = Column(String(128), nullable=False)
    has_data = Column(Boolean, nullable=False, default=True)
    object_key = Column(Text, nullable=True)
    raw_object_key = Column(Text, nullable=True)
    south = Column(Float, nullable=False)
    north = Column(Float, nullable=False)
    west = Column(Float, nullable=False)
    east = Column(Float, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    content_type = Column(String(64), nullable=False, default="image/png")
    etag = Column(String(128), nullable=True)
    observed_at = Column(DateTime(timezone=True), nullable=True)
    is_mock = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    dataset = relationship("ImageDataset", back_populates="assets")
    lp_metrics = relationship("LpTileMetric", back_populates="asset", uselist=False, cascade="all, delete-orphan")
    viirs_metrics = relationship("ViirsOverlayMetric", back_populates="asset", uselist=False, cascade="all, delete-orphan")
    satellite_metrics = relationship("SatelliteCloudMetric", back_populates="asset", uselist=False, cascade="all, delete-orphan")


class LpTileMetric(Base):
    __tablename__ = "lp_tile_metrics"
    __table_args__ = (
        CheckConstraint("min_bortle BETWEEN 1 AND 9", name="chk_lp_min_bortle"),
        CheckConstraint("max_bortle BETWEEN 1 AND 9", name="chk_lp_max_bortle"),
        CheckConstraint("dark_sky_ratio >= 0.0 AND dark_sky_ratio <= 1.0", name="chk_lp_dark_ratio"),
        CheckConstraint(
            "dark_category IN ('EXCELLENT', 'GOOD', 'MODERATE', 'URBAN')",
            name="chk_lp_dark_category",
        ),
        Index("idx_lp_metrics_bortle", "dark_category", "min_bortle", "dark_sky_ratio"),
    )

    asset_id = Column(BigInteger, ForeignKey("map_image_assets.id", ondelete="CASCADE"), primary_key=True)
    tile_key = Column(String(32), nullable=False)
    grid_lat = Column(Integer, nullable=False)
    grid_lon = Column(Integer, nullable=False)
    min_bortle = Column(SmallInteger, nullable=True)
    max_bortle = Column(SmallInteger, nullable=True)
    avg_bortle = Column(Float, nullable=True)
    dark_sky_ratio = Column(Float, nullable=True)
    dark_category = Column(String(16), nullable=True)
    bortle_histogram = Column(JSONB, nullable=True)

    asset = relationship("MapImageAsset", back_populates="lp_metrics")


class ViirsOverlayMetric(Base):
    __tablename__ = "viirs_overlay_metrics"
    __table_args__ = (
        CheckConstraint(
            "glow_pixel_ratio >= 0.0 AND glow_pixel_ratio <= 1.0",
            name="chk_viirs_glow_ratio",
        ),
    )

    asset_id = Column(BigInteger, ForeignKey("map_image_assets.id", ondelete="CASCADE"), primary_key=True)
    product_code = Column(String(32), nullable=False)
    granule_id = Column(String(128), nullable=False)
    composite_type = Column(String(64), nullable=True)
    mean_radiance = Column(Float, nullable=True)
    p95_radiance = Column(Float, nullable=True)
    glow_pixel_ratio = Column(Float, nullable=True)

    asset = relationship("MapImageAsset", back_populates="viirs_metrics")


class SatelliteCloudMetric(Base):
    __tablename__ = "satellite_cloud_metrics"
    __table_args__ = (
        CheckConstraint(
            "cloud_coverage_pct >= 0.0 AND cloud_coverage_pct <= 100.0",
            name="chk_sat_cloud_pct",
        ),
        CheckConstraint(
            "clear_sky_ratio >= 0.0 AND clear_sky_ratio <= 1.0",
            name="chk_sat_clear_ratio",
        ),
        Index("idx_sat_metrics_clear", "area_code", "clear_sky_ratio"),
    )

    asset_id = Column(BigInteger, ForeignKey("map_image_assets.id", ondelete="CASCADE"), primary_key=True)
    satellite_name = Column(String(32), nullable=False)
    channel = Column(String(32), nullable=False)
    area_code = Column(String(16), nullable=False)
    cloud_coverage_pct = Column(Float, nullable=True)
    clear_sky_ratio = Column(Float, nullable=True)
    regional_cloud_stats = Column(JSONB, nullable=True)

    asset = relationship("MapImageAsset", back_populates="satellite_metrics")


class Stay(Base):
    __tablename__ = "stays"
    __table_args__ = (
        CheckConstraint("lp_value BETWEEN 0 AND 15", name="chk_stays_lp_value"),
        CheckConstraint("bortle BETWEEN 1 AND 9", name="chk_stays_bortle"),
        CheckConstraint("sky_score >= 0.0 AND sky_score <= 100.0", name="chk_stays_sky_score"),
        Index("idx_stays_eval_bortle", "lp_eval_year", "bortle", "sky_score"),
        Index("idx_stays_bortle_coords", "bortle", "lat", "lon"),
        Index("idx_stays_bortle_asc_lp_coords", "bortle", "lp_value", "lat", "lon"),
        Index("idx_stays_coords_bortle", "lat", "lon", "bortle", "lp_value"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    external_content_id = Column(String(64), nullable=False, unique=True)
    title = Column(String(255), nullable=False)
    addr1 = Column(Text, nullable=True)
    addr2 = Column(Text, nullable=True)
    tel = Column(String(64), nullable=True)
    first_image = Column(Text, nullable=True)
    area_code = Column(String(16), nullable=True)
    sigungu_code = Column(String(16), nullable=True)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    region_tag = Column(String(64), nullable=True)
    lp_eval_year = Column(Integer, nullable=True)
    lp_value = Column(SmallInteger, nullable=True)
    bortle = Column(SmallInteger, nullable=True)
    bortle_name = Column(String(64), nullable=True)
    sky_score = Column(Float, nullable=True)
    naver_place_id = Column(String(64), nullable=True)
    evaluated_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    reviews = relationship("StayReview", back_populates="stay", cascade="all, delete-orphan")
    observation_logs = relationship("ObservationLog", back_populates="stay")


class StayReview(Base):
    __tablename__ = "stay_reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="chk_stay_reviews_rating"),
        CheckConstraint("sky_clarity_score BETWEEN 1 AND 5", name="chk_stay_reviews_clarity"),
        CheckConstraint(
            "cloud_coverage_pct_snapshot >= 0.0 AND cloud_coverage_pct_snapshot <= 100.0",
            name="chk_stay_reviews_cloud_pct",
        ),
        Index("idx_stay_reviews_stay_id", "stay_id", "created_at"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    stay_id = Column(BigInteger, ForeignKey("stays.id", ondelete="CASCADE"), nullable=False)
    rating = Column(SmallInteger, nullable=False)
    sky_clarity_score = Column(SmallInteger, nullable=True)
    visited_at = Column(DateTime(timezone=True), nullable=True)
    cloud_coverage_pct_snapshot = Column(Float, nullable=True)
    content = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    stay = relationship("Stay", back_populates="reviews")


class ObservationLog(Base):
    __tablename__ = "observation_logs"
    __table_args__ = (
        CheckConstraint("status IN ('DRAFT', 'PUBLISHED')", name="chk_obs_logs_status"),
        CheckConstraint("sky_clarity_score BETWEEN 1 AND 5", name="chk_obs_logs_clarity"),
        CheckConstraint("bortle_snapshot BETWEEN 1 AND 9", name="chk_obs_logs_bortle"),
        CheckConstraint(
            "avg_cloud_coverage_pct >= 0.0 AND avg_cloud_coverage_pct <= 100.0",
            name="chk_obs_logs_avg_cloud",
        ),
        CheckConstraint(
            "min_cloud_coverage_pct >= 0.0 AND min_cloud_coverage_pct <= 100.0",
            name="chk_obs_logs_min_cloud",
        ),
        CheckConstraint("observed_end_at >= observed_start_at", name="chk_obs_logs_window"),
        Index("idx_obs_logs_window", "status", "observed_start_at", "observed_end_at"),
        Index("idx_obs_logs_coords", "lat", "lon"),
        Index("idx_obs_logs_stay_id", "stay_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    stay_id = Column(BigInteger, ForeignKey("stays.id", ondelete="SET NULL"), nullable=True)
    title = Column(String(255), nullable=False)
    content = Column(Text, nullable=False, default="")
    tags = Column(JSONB, nullable=False, default=list)
    equipment_info = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, default="PUBLISHED")
    location_name = Column(String(255), nullable=False)
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    region_tag = Column(String(64), nullable=True)
    observed_start_at = Column(DateTime(timezone=True), nullable=False)
    observed_end_at = Column(DateTime(timezone=True), nullable=False)
    sky_clarity_score = Column(SmallInteger, nullable=True)
    bortle_snapshot = Column(SmallInteger, nullable=True)
    avg_cloud_coverage_pct = Column(Float, nullable=True)
    min_cloud_coverage_pct = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    stay = relationship("Stay", back_populates="observation_logs")
    media = relationship("ObservationLogMedia", back_populates="observation_log", cascade="all, delete-orphan")
    cloud_links = relationship("ObservationLogCloudAsset", back_populates="observation_log", cascade="all, delete-orphan")


class ObservationLogMedia(Base):
    __tablename__ = "observation_log_media"
    __table_args__ = (
        Index("idx_obs_media_log_order", "observation_log_id", "sort_order"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    observation_log_id = Column(
        BigInteger, ForeignKey("observation_logs.id", ondelete="CASCADE"), nullable=False
    )
    object_key = Column(Text, nullable=False)
    caption = Column(String(255), nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    is_cover = Column(Boolean, nullable=False, default=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    content_type = Column(String(64), nullable=False, default="image/webp")
    taken_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    observation_log = relationship("ObservationLog", back_populates="media")


class ObservationLogCloudAsset(Base):
    __tablename__ = "observation_log_cloud_assets"

    observation_log_id = Column(
        BigInteger, ForeignKey("observation_logs.id", ondelete="CASCADE"), primary_key=True
    )
    satellite_asset_id = Column(
        BigInteger, ForeignKey("map_image_assets.id", ondelete="CASCADE"), primary_key=True
    )
    display_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    observation_log = relationship("ObservationLog", back_populates="cloud_links")
    satellite_asset = relationship("MapImageAsset")
