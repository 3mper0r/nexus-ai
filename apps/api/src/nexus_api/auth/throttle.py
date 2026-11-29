"""Login throttling with bounded memory (ADR 0031, D12).

A fixed-capacity LRU map of failure timestamps per key (normalised email, client IP).
At capacity the least recently used key is evicted, so an attacker spraying random
emails or addresses cannot grow memory; eviction can only *forget* failures, which
weakens the throttle for evicted keys but never blocks anyone wrongly.

In memory and per process, like the other concurrency limits (an M6 item).
"""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Callable


class FailureWindow:
    def __init__(
        self,
        *,
        limit: int,
        window_seconds: float,
        max_keys: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._failures)

    def _recent(self, key: str) -> deque[float] | None:
        entries = self._failures.get(key)
        if entries is None:
            return None
        horizon = self._clock() - self._window
        while entries and entries[0] <= horizon:
            entries.popleft()
        if not entries:
            del self._failures[key]
            return None
        return entries

    def retry_after(self, key: str) -> float:
        """Seconds until another attempt is allowed (0: allowed now)."""
        entries = self._recent(key)
        if entries is None or len(entries) < self._limit:
            return 0.0
        # Growing delay: 1 s at the limit, doubling per further failure, at most the window.
        excess = len(entries) - self._limit
        delay = min(2.0**excess, self._window)
        return max(0.0, entries[-1] + delay - self._clock())

    def record_failure(self, key: str) -> None:
        entries = self._recent(key)
        if entries is None:
            entries = deque(maxlen=self._limit * 4)
            self._failures[key] = entries
        entries.append(self._clock())
        self._failures.move_to_end(key)
        while len(self._failures) > self._max_keys:
            self._failures.popitem(last=False)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)

    def undo_last(self, key: str) -> None:
        """Take back the most recent attempt (it turned out to be a success)."""
        entries = self._failures.get(key)
        if entries:
            entries.pop()
            if not entries:
                del self._failures[key]
