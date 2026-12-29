"""Async PostgreSQL (+ pgvector + pg_trgm) database engine and session management."""

from __future__ import annotations

import logging
from typing import AsyncGenerator, Optional, Tuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


engine: Optional[AsyncEngine] = None
async_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


def _ensure_engine() -> AsyncEngine:
    global engine, async_session_factory
    if engine is None:
        engine = create_async_engine(
            settings.DATABASE_URL,
            pool_size=settings.DB_POOL_SIZE,
            max_overflow=settings.DB_MAX_OVERFLOW,
            pool_pre_ping=True,
            echo=False,
        )
        async_session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    _ensure_engine()
    assert async_session_factory is not None
    return async_session_factory


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an AsyncSession."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def init_db() -> None:
    """Enable required PostgreSQL extensions and create v2 tables & indexes."""
    # Import models so metadata is populated
    import app.models.v2  # noqa: F401

    eng = _ensure_engine()
    async with eng.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_items_title_trgm "
                "ON items USING gin (title gin_trgm_ops)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_items_summary_trgm "
                "ON items USING gin (summary gin_trgm_ops)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_items_ai_tags_gin "
                "ON items USING gin (ai_tags)"
            )
        )
    logger.info("PostgreSQL v2 schema & extensions (vector, pg_trgm) initialized")


async def close_db() -> None:
    global engine, async_session_factory
    if engine is not None:
        await engine.dispose()
        engine = None
        async_session_factory = None
        logger.info("PostgreSQL connection pool closed")


async def check_db_health() -> Tuple[bool, bool]:
    """Return (postgres_connected, pgvector_enabled)."""
    try:
        eng = _ensure_engine()
        async with eng.connect() as conn:
            await conn.execute(text("SELECT 1"))
            res = await conn.execute(
                text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            )
            pgvector_ok = res.scalar() is not None
            return True, pgvector_ok
    except Exception as exc:
        logger.warning(f"PostgreSQL health check failed: {exc}")
        return False, False
