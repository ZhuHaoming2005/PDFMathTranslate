"""Subscribers receive wakeups only. The durable journal is the source of truth."""

import asyncio
import threading
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import suppress

from pdftrans.engine.models import TERMINAL
from pdftrans.storage.state_db import StateDB


class EventBus:
    def __init__(self, db: StateDB):
        self.db = db
        self._lock = threading.Lock()
        self._listeners: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = (
            defaultdict(set)
        )

    def publish(self, job_id: str):
        with self._lock:
            listeners = tuple(self._listeners.get(job_id, ()))
        for loop, event in listeners:
            # A loop may close or lose its wakeup pipe after commit. The stream
            # polls the journal as a fallback. Other listeners still need a wakeup.
            with suppress(RuntimeError, OSError):
                loop.call_soon_threadsafe(event.set)

    async def stream(
        self, job_id: str, last_id: int | None = None
    ) -> AsyncIterator[dict[str, object]]:
        event = asyncio.Event()
        subscriber = (asyncio.get_running_loop(), event)
        with self._lock:
            self._listeners[job_id].add(subscriber)
        try:
            snapshot = self.db.get(job_id)
            if last_id is None or last_id > snapshot.seq:
                last_id = snapshot.seq
                yield snapshot.model_dump(mode="json")
            if last_id == snapshot.seq and snapshot.status in TERMINAL:
                return
            cursor = int(last_id)
            while True:
                event.clear()
                rows = self.db.since(job_id, cursor)
                for row in rows:
                    cursor = row["seq"]
                    yield row
                # A completed event may be followed by a newer snapshot after
                # startup reconciliation or TTL cleanup, including across pages.
                if rows and rows[-1]["status"] in TERMINAL and cursor >= snapshot.seq:
                    return
                if not rows:
                    # A periodic read also recovers a commit whose wakeup was lost.
                    with suppress(TimeoutError):
                        await asyncio.wait_for(event.wait(), 1.0)
        except KeyError:
            # A terminal job may be deleted between authorization and replay.
            return
        finally:
            with self._lock:
                self._listeners[job_id].discard(subscriber)
                if not self._listeners[job_id]:
                    del self._listeners[job_id]
