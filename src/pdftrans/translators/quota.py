"""Short-held condition locks. No network, retry sleep, or tracker I/O under a lock."""

import threading
import time
from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager

from .types import TranslationError


class _Bucket:
    def __init__(self):
        self.gate = threading.Condition()
        self.active = 0
        self._limits: Counter[tuple[float, int]] = Counter()
        self._last_start = float("-inf")
        self._next_start = 0.0
        self.backoff_until = 0.0

    def acquire(self, qps: float, concurrency: int, check: Callable[[], None], deadline: float):
        while True:
            check()
            with self.gate:
                now = time.monotonic()
                if now >= deadline:
                    raise TranslationError("retry_budget_exhausted")
                # A faster test or term profile cannot reopen a slower profile's
                # admission window or exceed its active concurrency limit.
                rate, limit = qps, concurrency
                for group_rate, group_limit in self._limits:
                    rate, limit = min(rate, group_rate), min(limit, group_limit)
                start = max(self.backoff_until, self._next_start, self._last_start + 1 / rate)
                delay = start - now
                if self.active < limit and delay <= 0:
                    self._last_start = now
                    self._next_start = now + 1 / rate
                    self._limits[(qps, concurrency)] += 1
                    self.active += 1
                    return
                self.gate.wait(min(deadline - now, 0.05, delay if delay > 0 else 0.05))

    def release(self, qps: float, concurrency: int):
        with self.gate:
            self._limits[(qps, concurrency)] -= 1
            if not self._limits[(qps, concurrency)]:
                del self._limits[(qps, concurrency)]
            self.active -= 1
            self.gate.notify_all()


class QuotaManager:
    def __init__(self):
        self._groups: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def _bucket(self, group: str) -> _Bucket:
        with self._lock:
            if group not in self._groups:
                self._groups[group] = _Bucket()
            return self._groups[group]

    @contextmanager
    def permit(
        self, group: str, qps: float, concurrency: int, check: Callable[[], None], deadline: float
    ) -> Generator[None]:
        bucket = self._bucket(group)
        bucket.acquire(qps, concurrency, check, deadline)
        try:
            yield
        finally:
            bucket.release(qps, concurrency)

    def backoff(self, group: str, seconds: float):
        bucket = self._bucket(group)
        with bucket.gate:
            bucket.backoff_until = max(bucket.backoff_until, time.monotonic() + seconds)
            bucket.gate.notify_all()
