"""SQLAlchemy 2.x Async Engine and Session Management.

Provides connection pooling, async session factory (`async_sessionmaker`),
and health check capabilities for the PostgreSQL database.
"""

import asyncio
from collections.abc import AsyncGenerator
from typing import Any
import weakref

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
import structlog

from backend.core.config import get_settings
from backend.database.rls import apply_rls_context_to_sync_connection

logger = structlog.get_logger(__name__)

class _EngineState:
    engines: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
    sessionmakers: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
    raw_engines: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
    fallback_engine: AsyncEngine | None = None
    fallback_sessionmaker: async_sessionmaker[AsyncSession] | None = None
    fallback_raw_engine: AsyncEngine | None = None

_state = _EngineState()

def get_engine() -> AsyncEngine:
    """Return the AsyncEngine instance, isolated per event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None:
        if loop in _state.engines:
            return _state.engines[loop]
    elif _state.fallback_engine is not None:
        return _state.fallback_engine

    settings = get_settings().database
    url = settings.url
    if settings.use_pgbouncer and settings.pgbouncer_url:
        url = settings.pgbouncer_url

    engine_kwargs: dict[str, Any] = {
        "echo": settings.echo,
        "pool_pre_ping": True,
    }

    import sys
    is_celery = any("celery" in arg for arg in sys.argv)

    if is_celery:
        from sqlalchemy.pool import NullPool
        engine_kwargs["poolclass"] = NullPool
    elif "sqlite" not in url:
        engine_kwargs.update(
            {
                "pool_size": settings.pool_size,
                "max_overflow": settings.max_overflow,
                "pool_timeout": settings.pool_timeout,
                "pool_recycle": settings.pool_recycle,
            }
        )

    if settings.use_pgbouncer and "asyncpg" in url:
        engine_kwargs["connect_args"] = {"statement_cache_size": 0}

    logger.info("Initializing SQLAlchemy AsyncEngine", url=url.split("@")[-1], loop_id=id(loop) if loop else 0, is_celery=is_celery)
    engine = create_async_engine(url, **engine_kwargs)

    @event.listens_for(engine.sync_engine, "begin")
    def _bind_rls_on_begin(conn: Any) -> None:
        apply_rls_context_to_sync_connection(conn)

    if loop is not None:
        _state.engines[loop] = engine
    else:
        _state.fallback_engine = engine

    return engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return the async_sessionmaker isolated per event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None:
        if loop in _state.sessionmakers:
            return _state.sessionmakers[loop]
    elif _state.fallback_sessionmaker is not None:
        return _state.fallback_sessionmaker

    engine = get_engine()
    factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )

    if loop is not None:
        _state.sessionmakers[loop] = factory
    else:
        _state.fallback_sessionmaker = factory

    return factory


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an isolated AsyncSession per request."""
    session_maker = get_session_factory()
    async with session_maker() as session:
        try:
            yield session
        except Exception as exc:
            try:
                await session.rollback()
            except Exception:
                pass
            logger.error(
                "Database transaction rolled back due to error", error=str(exc)
            )
            raise
        finally:
            try:
                await session.close()
            except Exception:
                pass


def get_raw_engine() -> AsyncEngine:
    """Return the raw PostgreSQL AsyncEngine instance (bypassing PgBouncer), isolated per event loop.

    PERF-002: Reuses singleton engine across health checks instead of instantiating new engines per probe.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop is not None:
        if loop in _state.raw_engines:
            return _state.raw_engines[loop]
    elif _state.fallback_raw_engine is not None:
        return _state.fallback_raw_engine

    settings = get_settings().database
    url = settings.url
    raw_engine = create_async_engine(url, pool_pre_ping=True)

    if loop is not None:
        _state.raw_engines[loop] = raw_engine
    else:
        _state.fallback_raw_engine = raw_engine

    return raw_engine


async def check_db_health() -> bool:
    """Check database connectivity by executing SELECT 1.

    If PgBouncer is enabled, this checks both the PgBouncer route and the raw PostgreSQL route (if configured differently).
    """
    settings = get_settings().database

    try:
        # Check standard configured engine (could be PgBouncer or Postgres)
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

        # If PgBouncer is in use, verify raw Postgres as well to ensure the backend DB is up
        # PERF-002: Reuse singleton raw engine rather than creating and disposing per probe
        if settings.use_pgbouncer and settings.url:
            raw_engine = get_raw_engine()
            async with raw_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

        return True
    except Exception as exc:
        logger.warning("Database health check failed", error=str(exc))
        return False


async def close_db() -> None:
    """Dispose the database engines cleanly during application shutdown."""
    for loop, engine in list(_state.engines.items()):
        logger.info("Disposing SQLAlchemy AsyncEngine", loop_id=id(loop))
        await engine.dispose()
    _state.engines.clear()
    _state.sessionmakers.clear()

    for loop, engine in list(_state.raw_engines.items()):
        logger.info("Disposing raw SQLAlchemy AsyncEngine", loop_id=id(loop))
        await engine.dispose()
    _state.raw_engines.clear()

    if _state.fallback_engine:
        await _state.fallback_engine.dispose()
        _state.fallback_engine = None
        _state.fallback_sessionmaker = None

    if _state.fallback_raw_engine:
        await _state.fallback_raw_engine.dispose()
        _state.fallback_raw_engine = None
