"""
SQLAlchemy 1.4 / 2.0 dual-compatible database engine and session management
for the Starlight Stay service DB (works in both Airflow 2.9.3 and FastAPI).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator
from urllib.parse import quote_plus

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, declarative_base, sessionmaker

Base = declarative_base()

_ENGINE = None
_SESSION_FACTORY = None


def is_app_db_configured() -> bool:
    if os.getenv("APP_DATABASE_URL", "").strip():
        return True
    return bool(os.getenv("POSTGRES_USER", "").strip() and os.getenv("POSTGRES_PASSWORD", "").strip())


def get_app_database_url() -> str:
    explicit = os.getenv("APP_DATABASE_URL", "").strip()
    if explicit:
        return explicit

    user = os.getenv("POSTGRES_USER", "").strip()
    password = os.getenv("POSTGRES_PASSWORD", "").strip()
    host = os.getenv("APP_DB_HOST", "postgres").strip()
    port = os.getenv("APP_DB_PORT", "5432").strip()
    db_name = os.getenv("APP_DB_NAME", "starlight").strip()

    if not user or not password:
        raise RuntimeError(
            "APP_DATABASE_URL or POSTGRES_USER/POSTGRES_PASSWORD must be set in environment."
        )
    return f"postgresql+psycopg2://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db_name}"


def create_app_engine(database_url: str | None = None):
    url = database_url or get_app_database_url()
    return create_engine(url, pool_pre_ping=True, future=True)


def get_app_engine():
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = create_app_engine()
    return _ENGINE


def create_session_factory(database_url: str | None = None):
    engine = create_app_engine(database_url)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False, future=True)


def get_session_factory():
    global _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _SESSION_FACTORY = sessionmaker(
            bind=get_app_engine(),
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )
    return _SESSION_FACTORY


@contextmanager
def session_scope(database_url: str | None = None) -> Iterator[Session]:
    factory = create_session_factory(database_url) if database_url else get_session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
