"""Lightweight per-IP sliding-window rate limit for the public sandbox.

The counters live in memory, so they reset when the process restarts and are not shared
between workers. That is enough to stop one client from flooding a single demo instance.
"""

import math
import threading
from collections import defaultdict, deque


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, now: float) -> tuple[bool, int]:
        """Record a hit and return (allowed, retry_after_seconds)."""
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False, max(1, math.ceil(hits[0] + self.window - now))
            hits.append(now)
            if len(self._hits) > 10_000:
                self._evict(now)
            return True, 0

    def _evict(self, now: float) -> None:
        stale = [
            key for key, hits in self._hits.items() if not hits or hits[-1] <= now - self.window
        ]
        for key in stale:
            del self._hits[key]
