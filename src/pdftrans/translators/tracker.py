from __future__ import annotations

import threading
import time
from collections.abc import Callable

from .types import Cancelled, TranslationError, Usage, UsageBreakdown


class JobExecutionTracker:
    """Linearization point for cancellation, fatal errors, and HTTP admission."""

    def __init__(
        self, cancel_event: threading.Event | None = None, notify: Callable[[], None] | None = None
    ):
        self.cancel_event = cancel_event or threading.Event()
        self._lock = threading.Lock()
        self._notify = notify
        self.first_fatal_error: TranslationError | None = None
        self.term_error: str | None = None
        self.context_exceeded = False
        self._term_stopped = False
        self.in_flight: set[object] = set()
        self._usage = UsageBreakdown()

    def _changed(self):
        if self._notify:
            self._notify()

    def _check(self, term: bool):
        if self.first_fatal_error:
            raise TranslationError(self.first_fatal_error.code, fatal=True)
        if self.cancel_event.is_set():
            raise Cancelled()
        if term and self._term_stopped:
            raise TranslationError(self.term_error or "term_extraction_failed")

    def check(self, term: bool = False):
        with self._lock:
            self._check(term)

    def wait_for_retry(self, delay: float, *, term: bool) -> None:
        # A fatal term error stops extraction without setting the job's cancel
        # event. Bound the wait in that path so a sibling cannot stall the PDF.
        until = time.monotonic() + delay
        while True:
            self.check(term)
            remaining = until - time.monotonic()
            if remaining <= 0:
                return
            self.cancel_event.wait(min(remaining, 0.05) if term else remaining)

    def cancel(self):
        with self._lock:
            self.cancel_event.set()
        self._changed()

    def fail(self, error: TranslationError, *, term: bool = False):
        with self._lock:
            if term:
                self.term_error = self.term_error or error.code
                self._term_stopped |= error.fatal
            elif error.fatal and self.first_fatal_error is None:
                self.first_fatal_error = error
                self.cancel_event.set()
            elif error.code == "context_length":
                self.context_exceeded = True
        self._changed()

    def admit(self, term: bool) -> object:
        ticket = object()
        with self._lock:
            self._check(term)
            self.in_flight.add(ticket)
        self._changed()
        return ticket

    def finish(self, ticket: object, category: str, usage: Usage, unknown: bool):
        with self._lock:
            self.in_flight.remove(ticket)
            bucket: Usage = getattr(self._usage, category)
            bucket.add(usage)
            bucket.calls += 1
            self._usage.unknown_usage += int(unknown)
        self._changed()

    def cache_hit(self):
        with self._lock:
            self._usage.cache_hits += 1
        self._changed()

    def report(self, *, include_in_flight: bool = True) -> tuple[UsageBreakdown, str | None]:
        """Take the usage and reason for stopping at the same point in time."""
        with self._lock:
            usage = self._usage.model_copy(deep=True)
            if include_in_flight:
                usage.unknown_usage += len(self.in_flight)
            return usage, self.first_fatal_error.code if self.first_fatal_error else None

    def snapshot(self, *, include_in_flight: bool = False) -> UsageBreakdown:
        return self.report(include_in_flight=include_in_flight)[0]
