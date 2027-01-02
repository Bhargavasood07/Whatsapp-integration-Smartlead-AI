import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
import socket
from typing import Any, AsyncIterator
from urllib.parse import urlparse

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import settings
from app.db_sqlite import SQLitePool

logger = logging.getLogger(__name__)
_DEFAULT_SQLITE = str(Path(__file__).resolve().parents[2] / "smartlead_local.db")


class DatabasePool:
    """Async pool supporting Supabase/PostgreSQL with clean local SQLite fallback in demo mode."""

    def __init__(self, conninfo: str = "") -> None:
        self._conninfo = conninfo
        self._pool: AsyncConnectionPool | None = None
        self._sqlite: SQLitePool | None = None
        self.dialect: str = "postgres"

    async def open(self) -> None:
        conninfo = self._conninfo or settings.database_url
        if not conninfo:
            if settings.local_demo_mode:
                self._open_sqlite(_DEFAULT_SQLITE)
            else:
                logger.warning("DATABASE_URL is not configured; DB pool will not open.")
            return

        if conninfo.startswith("sqlite:///"):
            self._open_sqlite(conninfo.replace("sqlite:///", "", 1))
            return

        if self._pool is None:
            if settings.local_demo_mode:
                proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
                try:
                    if proactor_cls and isinstance(asyncio.get_running_loop(), proactor_cls):
                        self._open_sqlite(_DEFAULT_SQLITE)
                        return
                except RuntimeError:
                    pass
                parsed = urlparse(conninfo)
                if parsed.hostname:
                    try:
                        with socket.create_connection((parsed.hostname, parsed.port or 5432), timeout=0.25):
                            pass
                    except OSError:
                        logger.info("PostgreSQL not listening at %s; using local SQLite store cleanly.", parsed.hostname)
                        self._open_sqlite(_DEFAULT_SQLITE)
                        return

            pool_obj = AsyncConnectionPool(
                conninfo=conninfo,
                min_size=1,
                max_size=6,
                kwargs={
                    "row_factory": dict_row,
                    "autocommit": False,
                    "connect_timeout": 3,
                },
                open=False,
            )
            try:
                await pool_obj.open(wait=True, timeout=4.0)
                self._pool = pool_obj
                self.dialect = "postgres"
                logger.info("PostgreSQL connection pool opened.")
            except Exception as exc:
                await pool_obj.close()
                if settings.local_demo_mode:
                    logger.warning(
                        "PostgreSQL unreachable (%s); switching to local SQLite store at %s",
                        type(exc).__name__,
                        _DEFAULT_SQLITE,
                    )
                    self._open_sqlite(_DEFAULT_SQLITE)
                else:
                    raise

    def _open_sqlite(self, path: str) -> None:
        self._sqlite = SQLitePool(path)
        self._sqlite.open_sync()
        self.dialect = "sqlite"

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
            logger.info("PostgreSQL connection pool closed.")
        if self._sqlite is not None:
            self._sqlite.close_sync()
            self._sqlite = None
            logger.info("Local SQLite database closed.")

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        if self._sqlite is not None:
            async with self._sqlite.connection() as conn:
                yield conn
            return
        if self._pool is None:
            raise RuntimeError("Database pool is not initialized. Check DATABASE_URL.")
        async with self._pool.connection() as conn:
            yield conn

    @property
    def is_open(self) -> bool:
        return self._pool is not None or self._sqlite is not None


pool = DatabasePool()
