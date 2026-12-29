import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import settings

logger = logging.getLogger(__name__)


class DatabasePool:
    """Thin wrapper around psycopg AsyncConnectionPool with lazy initialization."""

    def __init__(self, conninfo: str = "") -> None:
        self._conninfo = conninfo
        self._pool: AsyncConnectionPool | None = None

    async def open(self) -> None:
        conninfo = self._conninfo or settings.database_url
        if not conninfo:
            logger.warning("DATABASE_URL is not configured; DB pool will not open.")
            return
        if self._pool is None:
            self._pool = AsyncConnectionPool(
                conninfo=conninfo,
                min_size=1,
                max_size=6,
                kwargs={"row_factory": dict_row, "autocommit": False},
                open=False,
            )
            await self._pool.open()
            logger.info("PostgreSQL connection pool opened.")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("PostgreSQL connection pool closed.")

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        if self._pool is None:
            raise RuntimeError("Database pool is not initialized. Check DATABASE_URL.")
        async with self._pool.connection() as conn:
            yield conn

    @property
    def is_open(self) -> bool:
        return self._pool is not None


pool = DatabasePool()
