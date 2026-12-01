"""Work that must finish after the request that started it has been cancelled.

A streaming response is cancelled through an anyio cancel scope, which re-delivers
cancellation at every await. ``await asyncio.shield(write)`` therefore returns at once
and leaves the write running detached: it still completes, but nothing waits for it.
Untracked, such a write could land after the generation slot was released (a client
told the run is over could read a stale row) or be cut off by shutdown, which disposes
the engine under it and leaks its connection.

``BackgroundWork`` tracks those tasks. Each answer or run gets its own ``group()``:
its slots are released once *its* pending work has landed (``after_pending``, bounded,
so a hung write can delay a slot but never leak it), and other runs never wait on it.
The service-wide root waits for every group at shutdown, within a bound, before the
engine is disposed (``drain``).

Failures are never lost: the caller of ``shielded`` gets the exception while it is
still waiting; once it has been cancelled, or for a task handed to ``track``, the
failure is logged here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import structlog

logger = structlog.stdlib.get_logger(__name__)

# Upper bound on holding a slot for a run's pending writes. Writes take milliseconds;
# the bound only matters if the database hangs (there is no statement timeout).
RELEASE_WAIT_SECONDS = 30.0
# After the drain bound, cancelled stragglers get this long to unwind.
CANCEL_GRACE_SECONDS = 2.0


class BackgroundWork:
    def __init__(self, parent: BackgroundWork | None = None) -> None:
        self._parent = parent
        self._tasks: set[asyncio.Task[Any]] = set()

    def group(self) -> BackgroundWork:
        """A tracker for one answer or run; its tasks also count for this one."""
        return BackgroundWork(parent=self)

    @property
    def pending(self) -> int:
        return sum(1 for task in self._tasks if not task.done())

    def _register(self, task: asyncio.Task[Any]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if self._parent is not None:
            self._parent._register(task)

    def track(self, task: asyncio.Task[Any]) -> None:
        """Track a task that is already running (e.g. one being cancelled, whose
        cleanup still writes). Nobody awaits it, so a failure is logged."""
        if task.done():
            return
        self._register(task)
        task.add_done_callback(_log_failure)

    async def shielded[T](self, coro: Coroutine[Any, Any, T]) -> T:
        """Run ``coro`` to completion even if the caller is cancelled meanwhile.

        The cancellation still reaches the caller (re-raised); only the write is
        protected from it."""
        task = asyncio.create_task(coro)
        self._register(task)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # The caller is gone: from now on a failure of the write is logged here.
            # (Also when the write had just finished: its exception is retrieved.)
            task.add_done_callback(_log_failure)
            raise

    def after_pending(
        self, callback: Callable[[], None], *, timeout_seconds: float = RELEASE_WAIT_SECONDS
    ) -> None:
        """Call ``callback`` exactly once: when every task pending now has finished
        (at once if there is none), or after ``timeout_seconds`` at the latest."""
        pending = [task for task in self._tasks if not task.done()]
        if not pending:
            callback()
            return
        called = False
        remaining = len(pending)

        def fire(reason: str) -> None:
            nonlocal called
            if called:
                return
            called = True
            timer.cancel()
            if reason == "timeout":
                logger.warning("background_release_timed_out", tasks=remaining)
            callback()

        def one_done(_: asyncio.Task[Any]) -> None:
            nonlocal remaining
            remaining -= 1
            if remaining == 0:
                fire("done")

        timer = asyncio.get_running_loop().call_later(timeout_seconds, fire, "timeout")
        for task in pending:
            task.add_done_callback(one_done)

    async def drain(
        self, timeout_seconds: float, *, cancel_grace_seconds: float = CANCEL_GRACE_SECONDS
    ) -> None:
        """Wait for tracked work, including work started while waiting. After
        ``timeout_seconds`` the rest is cancelled and given ``cancel_grace_seconds``
        to unwind; shutdown never waits longer than the two bounds together."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        while pending := {task for task in self._tasks if not task.done()}:
            left = deadline - loop.time()
            if left <= 0:
                break
            # asyncio.wait, not gather: waiting must not cancel the work on timeout.
            await asyncio.wait(pending, timeout=left)
        stuck = {task for task in self._tasks if not task.done()}
        if not stuck:
            return
        logger.warning("background_work_cancelled_at_shutdown", tasks=len(stuck))
        for task in stuck:
            task.cancel()
        _, still = await asyncio.wait(stuck, timeout=cancel_grace_seconds)
        if still:
            logger.error("background_work_ignored_cancellation", tasks=len(still))


def _log_failure(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    if (exc := task.exception()) is not None:
        logger.error("background_write_failed", exc_info=exc)
