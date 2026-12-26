"""Database engine/session.

The engine is created lazily on first use, so importing the app (contract tests, OpenAPI)
never needs a database.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .config import get_settings


@lru_cache
def get_engine() -> Engine:
    # Supabase session pooler: keep the pool small (free tier connection limits).
    return create_engine(
        get_settings().database_url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=1800
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def new_session() -> Session:
    return _session_factory()()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request; routes commit explicitly."""
    with new_session() as session:
        yield session


def reset_engine() -> None:
    """Drop cached engine/settings (tests switching DATABASE_URL)."""
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    get_engine.cache_clear()
    _session_factory.cache_clear()
    get_settings.cache_clear()
