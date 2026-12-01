"""BackgroundWork: writes outlive a cancelled caller, failures are never lost, slots are
released per run and within a bound, and shutdown never hangs."""

from __future__ import annotations

import asyncio
import time

import pytest
import structlog

from nexus_api.core.background import BackgroundWork
from tests.conftest import wait_until

# --- cancellation ----------------------------------------------------------------------


async def test_a_cancelled_caller_does_not_cancel_the_write_but_is_still_cancelled() -> None:
    work = BackgroundWork()
    written = asyncio.Event()

    async def write() -> None:
        await asyncio.sleep(0.05)
        written.set()

    caller = asyncio.create_task(work.shielded(write()))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert caller.cancelled(), "the cancellation propagates to the caller"
    assert work.pending == 1
    await work.drain(timeout_seconds=5)
    assert written.is_set()
    assert work.pending == 0


# --- exceptions ------------------------------------------------------------------------


async def test_a_waiting_caller_gets_the_failure_and_nothing_else_logs_it() -> None:
    async def write() -> None:
        raise RuntimeError("database down")

    with structlog.testing.capture_logs() as logs, pytest.raises(RuntimeError, match="down"):
        await BackgroundWork().shielded(write())
    await asyncio.sleep(0)
    assert not [e for e in logs if e["event"] == "background_write_failed"]


async def test_a_failure_after_the_caller_was_cancelled_is_logged() -> None:
    work = BackgroundWork()
    gate = asyncio.Event()

    async def write() -> None:
        await gate.wait()
        raise RuntimeError("database down")

    with structlog.testing.capture_logs() as logs:
        caller = asyncio.create_task(work.shielded(write()))
        await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        gate.set()
        await work.drain(timeout_seconds=5)
        await asyncio.sleep(0)
    assert [e["event"] for e in logs] == ["background_write_failed"]


async def test_a_failure_of_a_tracked_task_is_logged() -> None:
    async def cleanup() -> None:
        await asyncio.sleep(0)
        raise RuntimeError("cleanup failed")

    work = BackgroundWork()
    with structlog.testing.capture_logs() as logs:
        work.track(asyncio.create_task(cleanup()))
        await work.drain(timeout_seconds=5)
        await asyncio.sleep(0)
    assert [e["event"] for e in logs] == ["background_write_failed"]


# --- slot release ----------------------------------------------------------------------


def test_after_pending_runs_at_once_when_idle() -> None:
    released: list[str] = []
    BackgroundWork().after_pending(lambda: released.append("slot"))
    assert released == ["slot"]


async def test_a_slot_waits_for_its_own_run_only() -> None:
    root = BackgroundWork()
    mine, other = root.group(), root.group()
    mine_gate, other_gate = asyncio.Event(), asyncio.Event()
    released: list[str] = []

    caller_mine = asyncio.create_task(mine.shielded(mine_gate.wait()))
    caller_other = asyncio.create_task(other.shielded(other_gate.wait()))
    await asyncio.sleep(0)
    assert root.pending == 2, "the root sees every group's work (for shutdown)"

    mine.after_pending(lambda: released.append("mine"))
    mine_gate.set()
    await caller_mine
    await wait_until(lambda: released == ["mine"])  # not held by the other run

    other_gate.set()
    await caller_other
    assert released == ["mine"], "called exactly once"


async def test_a_hung_write_delays_the_slot_but_never_leaks_it() -> None:
    work = BackgroundWork()
    released: list[str] = []
    caller = asyncio.create_task(work.shielded(asyncio.Event().wait()))
    await asyncio.sleep(0)

    with structlog.testing.capture_logs() as logs:
        work.after_pending(lambda: released.append("slot"), timeout_seconds=0.05)
        await wait_until(lambda: released == ["slot"])
    assert [e["event"] for e in logs] == ["background_release_timed_out"]

    caller.cancel()
    await work.drain(timeout_seconds=0.01, cancel_grace_seconds=1)
    assert released == ["slot"], "not released a second time"


# --- shutdown --------------------------------------------------------------------------


async def test_drain_waits_for_work_started_while_draining() -> None:
    work = BackgroundWork()
    done: list[str] = []

    async def second() -> None:
        done.append("second")

    async def first() -> None:
        await asyncio.sleep(0.02)
        work.track(asyncio.create_task(second()))
        done.append("first")

    work.track(asyncio.create_task(first()))
    await work.drain(timeout_seconds=5)
    assert sorted(done) == ["first", "second"]


async def test_drain_cancels_stragglers_after_its_bound() -> None:
    work = BackgroundWork()
    stuck = asyncio.create_task(asyncio.sleep(60))
    work.track(stuck)
    await work.drain(timeout_seconds=0.05)
    assert stuck.cancelled()
    assert work.pending == 0


async def test_drain_is_bounded_even_if_a_task_ignores_cancellation() -> None:
    release = asyncio.Event()

    async def stubborn() -> None:
        while not release.is_set():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                continue  # ignores cancellation

    work = BackgroundWork()
    task = asyncio.create_task(stubborn())
    work.track(task)
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        await work.drain(timeout_seconds=0.05, cancel_grace_seconds=0.1)
    assert time.monotonic() - started < 2
    assert "background_work_ignored_cancellation" in [e["event"] for e in logs]
    release.set()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
