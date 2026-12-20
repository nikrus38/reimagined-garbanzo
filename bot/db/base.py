from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def make_engine(db_path: str) -> AsyncEngine:
    """SQLite: один файл, ничего больше не нужно личному боту."""
    return create_async_engine(f"sqlite+aiosqlite:///{db_path}")


def make_pool(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)
