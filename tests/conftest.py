import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings, get_settings
from app.storage import db

ROOT = Path(__file__).resolve().parents[1]
TEST_DB = "trendguard_test"


@pytest.fixture
def settings() -> Settings:
    """Settings với giá trị mặc định, không đọc .env của máy."""
    return Settings(_env_file=None)


# --- DB thật (marker `db`) ------------------------------------------------------
async def _ensure_database(admin_url: str) -> None:
    conn = await asyncpg.connect(admin_url, timeout=3)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", TEST_DB)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def db_url() -> Iterator[str]:
    """Tạo DB `trendguard_test` (cùng server với DATABASE_URL) và migrate tới head.

    Tự skip nếu Postgres không chạy (`docker compose up -d postgres`).
    """
    url = make_url(get_settings().database_url)
    admin = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        asyncio.run(_ensure_database(admin))
    except (OSError, asyncpg.PostgresError, TimeoutError) as e:
        pytest.skip(f"Postgres không sẵn sàng: {e}")

    test_url = url.set(database=TEST_DB).render_as_string(hide_password=False)
    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = test_url
    _clear_caches()
    try:
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        yield test_url
    finally:
        if old is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = old
        _clear_caches()


def _clear_caches() -> None:
    """Settings/engine dùng chung có cache → xoá để trỏ đúng DB test."""
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db.get_sessionmaker.cache_clear()


@pytest.fixture
async def db_session(db_url: str) -> AsyncIterator[AsyncSession]:
    """Session tới DB test; dọn sạch dữ liệu sau mỗi test."""
    engine = create_async_engine(db_url, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as session:
            yield session
    finally:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "TRUNCATE candles, symbols, universe_snapshots, derivatives_snapshots, "
                "signals, signal_events"
            )
        await engine.dispose()
        await db.get_engine().dispose()  # engine dùng chung gắn với event loop của test


_TABLES = "candles, symbols, universe_snapshots, derivatives_snapshots, signals, signal_events"


@pytest.fixture
async def clean_db(db_url: str) -> AsyncIterator[str]:
    """DB test sạch trước và sau test (cho code dùng `session_scope()` dùng chung)."""
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"TRUNCATE {_TABLES}")
        yield db_url
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"TRUNCATE {_TABLES}")
    finally:
        await engine.dispose()
        await db.get_engine().dispose()
