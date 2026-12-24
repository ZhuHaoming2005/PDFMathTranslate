"""Bound cross-thread progress updates. Final results always travel separately."""

import threading
from collections import deque
from collections.abc import Callable

from pdftrans.engine.models import JobEvent


class ProgressBuffer:
    def __init__(self, notify: Callable[[], object] | None = None):
        self._lock = threading.Lock()
        self._notify = notify
        self._events: deque[JobEvent] = deque(maxlen=64)

    def put(self, event: JobEvent):
        """Wake the consumer only when transitioning from empty to nonempty."""
        with self._lock:
            wake = not self._events
            if self._events and self._events[-1].stage == event.stage:
                self._events[-1] = event
            else:
                self._events.append(event)
        if wake and self._notify:
            self._notify()

    def drain(self) -> list[JobEvent]:
        with self._lock:
            events = list(self._events)
            self._events.clear()
            return events
