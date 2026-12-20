import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import bot.db.models  # noqa: F401 - регистрация таблиц
from bot.db.base import Base


@pytest_asyncio.fixture
async def session():
    """Изолированная in-memory SQLite-сессия на каждый тест."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    pool = async_sessionmaker(engine, expire_on_commit=False)
    async with pool() as s:
        yield s
    await engine.dispose()
