import os
from typing import AsyncGenerator
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from app.db.models import Base

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:test123@localhost:5432/orchflow"
)

# SQLAlchemy needs postgresql+asyncpg:// scheme for async
ASYNC_DATABASE_URL = DATABASE_URL.replace(
    "postgresql://", "postgresql+asyncpg://"
).replace(
    "postgres://", "postgresql+asyncpg://"
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(
            ASYNC_DATABASE_URL,
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,   # detect stale connections
            echo=False,           # set True to log all SQL
        )
    return _engine


def get_session_factory() -> async_sessionmaker:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,  # keep objects usable after commit
            autoflush=False,
            autocommit=False,
        )
    return _session_factory


async def init_db():
    """
    Verify database connectivity and required schema.
    Schema changes must be applied via Alembic, not create_all().
    """
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(text("SELECT 1"))

        def get_table_names(sync_conn):
            return set(inspect(sync_conn).get_table_names())

        existing_tables = await conn.run_sync(get_table_names)

    required_tables = {"users", "api_keys", "runs", "tasks", "llm_providers"}
    missing_tables = sorted(required_tables - existing_tables)
    if missing_tables:
        raise RuntimeError(
            "Database schema is not up to date. "
            f"Missing tables: {missing_tables}. "
            "Run `uv run alembic upgrade head` before starting the API."
        )

    print("[orchflow] database connection and schema ready")


async def close_db():
    """Dispose engine on shutdown."""
    global _engine
    if _engine:
        await _engine.dispose()
        _engine = None


# ── FastAPI dependency ────────────────────────────────────────────────────────

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency — yields a session per request, commits on success,
    rolls back on exception, always closes.

    Usage:
        async def my_route(db: AsyncSession = Depends(get_db)):
            result = await db.execute(select(Run))
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
