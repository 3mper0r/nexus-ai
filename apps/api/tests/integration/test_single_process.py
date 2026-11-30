"""Exactly one API process per database in production (M6, ADR 0037, amendment A.7)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from sqlalchemy import text

from nexus_api.core.config import Settings
from nexus_api.core.single_process import SINGLE_PROCESS_LOCK_KEY, ProcessLock, SecondProcessError
from nexus_api.db.engine import create_engine
from nexus_api.main import create_app
from tests.conftest import ClientFactory, wait_until_accepting
from tests.fakes import HashEmbedder

pytestmark = pytest.mark.integration

FAST = 0.1  # watchdog interval for tests (seconds)


async def _terminate_lock_holder(settings: Settings) -> None:
    """What a PostgreSQL restart does to the lock holder: its session ends."""
    admin = create_engine(settings)
    try:
        async with admin.begin() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND objid = (:key & 4294967295)::oid AND granted"
                ),
                {"key": SINGLE_PROCESS_LOCK_KEY},
            )
    finally:
        await admin.dispose()


async def _holder_pid(settings: Settings) -> int | None:
    admin = create_engine(settings)
    try:
        async with admin.connect() as conn:
            return (
                await conn.execute(
                    text(
                        "SELECT pid FROM pg_locks WHERE locktype = 'advisory' "
                        "AND objid = (:key & 4294967295)::oid AND granted"
                    ),
                    {"key": SINGLE_PROCESS_LOCK_KEY},
                )
            ).scalar_one_or_none()
    finally:
        await admin.dispose()


async def _acquire_when_free(lock: ProcessLock, within: float = 5.0) -> None:
    """The terminated session needs a moment to end and free the lock."""
    deadline = asyncio.get_running_loop().time() + within
    while True:
        try:
            await lock.acquire()
            return
        except SecondProcessError:
            if asyncio.get_running_loop().time() > deadline:
                raise
            await asyncio.sleep(0.02)


async def _wait_for(condition: Callable[[], bool], within: float = 5.0) -> None:
    for _ in range(int(within / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    pytest.fail("condition not reached")


async def test_a_second_process_refuses_to_start_and_a_restart_is_not_blocked(
    migrated_settings: Settings,
) -> None:
    first, second = create_engine(migrated_settings), create_engine(migrated_settings)
    try:
        lock = ProcessLock(first, on_lost=lambda: None)
        await lock.acquire()
        with pytest.raises(SecondProcessError, match="exactly one is supported"):
            await ProcessLock(second, on_lost=lambda: None).acquire()
        await lock.release()
        # The first process is gone (lock released): a new one starts.
        again = ProcessLock(second, on_lost=lambda: None)
        await again.acquire()
        await again.release()
    finally:
        await first.dispose()
        await second.dispose()


async def test_a_lost_lock_is_reacquired_and_a_second_process_is_still_refused(
    migrated_settings: Settings,
) -> None:
    """Regression (M6 audit F3): after a database restart the API kept running without
    the lock, and a second API process could start next to it."""
    first, second = create_engine(migrated_settings), create_engine(migrated_settings)
    lost: list[bool] = []
    try:
        lock = ProcessLock(first, check_interval=FAST, on_lost=lambda: lost.append(True))
        await lock.acquire()
        lock.start_watchdog()
        before = await _holder_pid(migrated_settings)
        await _terminate_lock_holder(migrated_settings)
        for _ in range(250):  # re-taken on a new session (a new backend pid)
            now = await _holder_pid(migrated_settings)
            if now is not None and now != before and lock.held:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("the lost lock was not re-acquired")
        with pytest.raises(SecondProcessError):
            await ProcessLock(second, on_lost=lambda: None).acquire()
        assert lost == []
        await lock.release()
    finally:
        await first.dispose()
        await second.dispose()


async def test_a_process_whose_lock_was_taken_over_is_told_to_stop(
    migrated_settings: Settings,
) -> None:
    """If another process takes the lock while ours was lost, ours must stop serving:
    the holder of the lock is the one process."""
    first, second = create_engine(migrated_settings), create_engine(migrated_settings)
    lost: list[bool] = []
    try:
        lock = ProcessLock(first, check_interval=1.0, on_lost=lambda: lost.append(True))
        await lock.acquire()
        lock.start_watchdog()
        await _terminate_lock_holder(migrated_settings)
        other = ProcessLock(second, on_lost=lambda: None)
        await _acquire_when_free(other)  # the competitor wins the race
        await _wait_for(lambda: lost == [True])
        assert not lock.held
        await lock.release()  # releasing a lost lock is safe and does not free the other's
        with pytest.raises(SecondProcessError):
            await ProcessLock(first, on_lost=lambda: None).acquire()
        await other.release()
    finally:
        await first.dispose()
        await second.dispose()


async def test_release_survives_a_dead_lock_connection(migrated_settings: Settings) -> None:
    engine = create_engine(migrated_settings)
    try:
        lock = ProcessLock(engine, check_interval=60, on_lost=lambda: None)
        await lock.acquire()
        await _terminate_lock_holder(migrated_settings)
        await lock.release()  # must not raise during shutdown
    finally:
        await engine.dispose()


async def test_readiness_reports_a_lost_lock(
    migrated_settings: Settings, client_for: ClientFactory
) -> None:
    """While the lock is lost (database restart, until it is re-taken) the API is not
    ready, so nothing routes new work to a process that may not be the only one."""

    class LostLock:
        held = False

        async def release(self) -> None:
            pass

    app = create_app(migrated_settings, embedder=HashEmbedder())
    async with client_for(app) as client:
        await wait_until_accepting(app)
        assert (await client.get("/api/v1/health/ready")).status_code == 200
        app.state.process_lock = LostLock()
        response = await client.get("/api/v1/health/ready")
        app.state.process_lock = None
    assert response.status_code == 503
    assert response.json()["checks"]["single_process_lock"] == {
        "status": "down",
        "latency_ms": None,
        "error": "lost",
    }
