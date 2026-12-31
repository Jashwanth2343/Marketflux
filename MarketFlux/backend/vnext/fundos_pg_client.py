import asyncio
import logging
import os
from typing import Optional

import asyncpg

logger = logging.getLogger(__name__)

_POOL: Optional[asyncpg.Pool] = None
_POOL_LOCK: Optional[asyncio.Lock] = None


def _get_pool_lock() -> asyncio.Lock:
    """Lazily bind lock to the active event loop."""
    global _POOL_LOCK
    if _POOL_LOCK is None:
        _POOL_LOCK = asyncio.Lock()
    return _POOL_LOCK


def get_pg_dsn() -> Optional[str]:
    return (os.getenv("SUPABASE_DB_URL")
            or os.getenv("MARKETFLUX_VNEXT_DATABASE_URL")
            or os.getenv("FUNDOS_DATABASE_URL"))


def is_pg_configured() -> bool:
    return bool(get_pg_dsn())


class PooledConnection:
    def __init__(self, pool: asyncpg.Pool, connection: asyncpg.Connection):
        self._pool = pool
        self._connection = connection
        self._released = False

    def __getattr__(self, item):
        return getattr(self._connection, item)

    async def close(self):
        if not self._released:
            await self._pool.release(self._connection)
            self._released = True


async def get_pg_pool() -> asyncpg.Pool:
    global _POOL

    if _POOL is not None:
        return _POOL

    async with _get_pool_lock():
        if _POOL is not None:
            return _POOL

        db_url = get_pg_dsn()
        if not db_url:
            raise ValueError("MARKETFLUX_VNEXT_DATABASE_URL or FUNDOS_DATABASE_URL must be set")

        min_size = int(os.getenv("PG_POOL_MIN_SIZE", "2"))
        max_size = int(os.getenv("PG_POOL_MAX_SIZE", "15"))
        command_timeout = float(os.getenv("PG_COMMAND_TIMEOUT", "30"))

        pool_kwargs = dict(
            min_size=min_size,
            max_size=max_size,
            command_timeout=command_timeout,
        )
        # Supabase / PgBouncer transaction pooler (port 6543) requires disabling
        # asyncpg's client-side prepared statement cache.
        if ":6543/" in db_url or "pgbouncer=true" in db_url.lower():
            pool_kwargs["statement_cache_size"] = 0

        _POOL = await asyncpg.create_pool(db_url, **pool_kwargs)
        logger.info(
            "Initialized shared Postgres pool (min=%d, max=%d, timeout=%.0fs).",
            min_size, max_size, command_timeout,
        )
        return _POOL


async def get_pg_connection() -> PooledConnection:
    pool = await get_pg_pool()
    connection = await pool.acquire()
    return PooledConnection(pool, connection)


async def close_pg_pool() -> None:
    global _POOL

    if _POOL is not None:
        await _POOL.close()
        _POOL = None
        logger.info("Closed shared Postgres pool.")
