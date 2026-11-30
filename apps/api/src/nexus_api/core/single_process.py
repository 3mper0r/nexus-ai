"""Exactly one API process (M6, ADR 0037, amendment A.7).

Generation and agent slots, login throttling and the ingestion queue live in process
memory. A second API process (``--workers 2``, a second container, a stray restart)
would multiply them. In production the lifespan therefore holds a PostgreSQL
session-level advisory lock for the process's lifetime; a process that cannot take it
refuses to start.

The lock lives as long as its database session. A crash ends the session and frees the
lock, so a restart is never blocked. A **database restart** (or a terminated session)
frees it too, while this process keeps running: before the M6 audit (finding F3) the
API then served without the lock, and a second process could start next to it. A
watchdog now checks the lock's session every ``check_interval`` seconds:

* session gone → the API reports not ready and tries to take the lock again on a new
  session (retrying while the database is unreachable);
* taken again → ready again;
* another process holds it → ``on_lost`` is called (production: graceful shutdown), so
  the lock holder stays the only process. The window in which both run is at most one
  interval.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

logger = structlog.get_logger(__name__)

# Arbitrary, fixed key: "NEXUS single API".
SINGLE_PROCESS_LOCK_KEY = 0x4E5855_534150
_STATEMENT_TIMEOUT_S = 5.0


class SecondProcessError(RuntimeError):
    """Another NEXUS API process already holds the single-process lock."""


class ProcessLock:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        on_lost: Callable[[], None],
        check_interval: float = 5.0,
    ) -> None:
        self._engine = engine
        self._on_lost = on_lost
        self._interval = check_interval
        self._connection: AsyncConnection | None = None
        self._watchdog: asyncio.Task[None] | None = None
        self.held = False

    async def acquire(self) -> None:
        """Take the lock or raise ``SecondProcessError`` (startup: fail closed)."""
        if not await self._try_take():
            raise SecondProcessError(
                "another NEXUS API process is already running against this database; "
                "exactly one is supported (ADR 0037)"
            )

    def start_watchdog(self) -> None:
        self._watchdog = asyncio.create_task(self._watch(), name="single-process-lock")

    async def release(self) -> None:
        """Shutdown: stop watching and free the lock. Never raises: the session may
        already be gone (database restart), which freed the lock anyway."""
        if self._watchdog is not None:
            self._watchdog.cancel()
            await asyncio.gather(self._watchdog, return_exceptions=True)
            self._watchdog = None
        if self._connection is not None and self.held:
            try:
                # Explicitly: closing returns the connection to the pool, where a
                # session-level lock would survive (found by test, M6).
                await asyncio.wait_for(
                    self._connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": SINGLE_PROCESS_LOCK_KEY},
                    ),
                    _STATEMENT_TIMEOUT_S,
                )
                await self._connection.commit()
            except Exception as exc:  # shutdown must go on
                logger.warning("single_process_unlock_failed", error_type=type(exc).__name__)
        self.held = False
        await self._drop_connection()

    async def _try_take(self) -> bool:
        await self._drop_connection()
        connection = await asyncio.wait_for(self._engine.connect(), _STATEMENT_TIMEOUT_S)
        try:
            acquired = bool(
                (
                    await asyncio.wait_for(
                        connection.execute(
                            text("SELECT pg_try_advisory_lock(:key)"),
                            {"key": SINGLE_PROCESS_LOCK_KEY},
                        ),
                        _STATEMENT_TIMEOUT_S,
                    )
                ).scalar_one()
            )
            await connection.commit()
        except BaseException:
            await self._close_quietly(connection)
            raise
        if not acquired:
            await self._close_quietly(connection)
            return False
        self._connection = connection
        self.held = True
        return True

    async def _alive(self) -> bool:
        if self._connection is None:
            return False
        try:
            await asyncio.wait_for(self._connection.execute(text("SELECT 1")), _STATEMENT_TIMEOUT_S)
            await self._connection.commit()
        except Exception:  # any failure: the session is gone
            return False
        return True

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            if self.held and await self._alive():
                continue
            if self.held:
                self.held = False
                logger.warning("single_process_lock_lost")
            try:
                taken = await self._try_take()
            except Exception as exc:  # database unreachable: retry
                logger.warning("single_process_lock_retry", error_type=type(exc).__name__)
                continue
            if taken:
                logger.warning("single_process_lock_reacquired")
                continue
            logger.error(
                "single_process_lock_taken_by_another_process",
                action="stopping this process (exactly one API process is supported)",
            )
            self._on_lost()
            return

    async def _drop_connection(self) -> None:
        if self._connection is not None:
            connection, self._connection = self._connection, None
            await self._close_quietly(connection)

    @staticmethod
    async def _close_quietly(connection: AsyncConnection) -> None:
        # Never return a lock session to the pool; the session may already be dead.
        with contextlib.suppress(Exception):
            await connection.invalidate()
        with contextlib.suppress(Exception):
            await connection.close()
