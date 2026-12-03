"""The run store's lease in Postgres (M6-04, docs/m6-04-run-store.md): the one engine process
whose memory keeps the runs holds a **session advisory lock**, on a connection it never gives
back.

The lock lasts exactly as long as the database's session does, so there is no clock to trust: a
process that has its connection has the lock, and one that has lost it doesn't. Before each
write to the run state the process asks over that connection. **It must reach Postgres directly,
or through a pooler in session mode:** a pooler that hands the connection's server session to
others between transactions would make the lock meaningless.

It takes one connection of the pool for as long as it holds the lease. One lease per database
schema.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from guardrail_engine.guard.run_ledger import RunStateUnavailable

logger = logging.getLogger("guardrail_engine.runs")

_TRY_LOCK = (
    "SELECT pg_try_advisory_lock(hashtextextended('mute:run-store:' || current_schema(), 0))"
)
DEFAULT_TIMEOUT_S = 2.0
RETRY_AFTER_S = 1.0
"""While another process holds the lease, it is asked for at most this often."""


class PostgresRunLease:
    """A :class:`~guardrail_engine.guard.run_ledger.RunLease` over ``pool``."""

    def __init__(
        self,
        pool: Any,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        retry_after_s: float = RETRY_AFTER_S,
    ) -> None:
        self._pool = pool
        self._timeout_s = timeout_s
        self._retry_after_s = retry_after_s
        self._connection: Any = None
        self._generation = 0
        self._refused_until = 0.0
        self._lock = asyncio.Lock()
        self._closed = False

    def __repr__(self) -> str:
        return "PostgresRunLease()"

    async def hold(self) -> int:
        async with self._lock:
            if self._closed:
                raise RunStateUnavailable("the run store's lease is closed")
            if self._connection is not None:
                try:
                    async with asyncio.timeout(self._timeout_s):
                        await self._connection.fetchval("SELECT 1")  # alive: so is its lock
                    return self._generation
                except Exception as exc:
                    logger.error("the run store's lease is lost (%s)", type(exc).__name__)
                    await self._drop(lost=True)
            await self._take()
            return self._generation

    async def _take(self) -> None:
        loop = asyncio.get_running_loop()
        if loop.time() < self._refused_until:
            raise RunStateUnavailable("another process holds the run store's lease")
        connection = None
        try:
            async with asyncio.timeout(self._timeout_s):
                connection = await self._pool.acquire()
                taken = await connection.fetchval(_TRY_LOCK)
        except BaseException as exc:
            if connection is not None:
                await self._release(connection, lost=True)
            if not isinstance(exc, Exception):
                raise
            raise RunStateUnavailable("the run store's lease can't be asked for") from None
        if taken is not True:
            await self._release(connection, lost=False)
            self._refused_until = loop.time() + self._retry_after_s
            raise RunStateUnavailable("another process holds the run store's lease")
        self._connection = connection
        self._generation += 1
        logger.info("the run store's lease is held")

    async def _drop(self, *, lost: bool) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            await self._release(connection, lost=lost)

    async def _release(self, connection: Any, *, lost: bool) -> None:
        """Give the connection back. A lost one is ended first, so that the server drops its
        locks. (Giving back a good one drops them too: the pool resets the session.)"""
        try:
            if lost:
                connection.terminate()
            async with asyncio.timeout(self._timeout_s):
                await self._pool.release(connection)
        except Exception as exc:
            logger.warning("a lease connection wasn't given back (%s)", type(exc).__name__)

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            await self._drop(lost=False)


__all__ = ["PostgresRunLease"]
