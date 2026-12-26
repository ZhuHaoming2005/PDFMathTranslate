"""One non-daemon child, one duplex pipe per generation, and a publish/cleanup handshake."""

from __future__ import annotations

import contextlib
import hashlib
import multiprocessing as mp
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from pdftrans.config.models import ProviderProfile
from pdftrans.engine.models import Execution, JobEvent, Result
from pdftrans.storage.workspace import remove_attempt
from pdftrans.translators.pipeline import Resources, test_profile
from pdftrans.translators.tracker import JobExecutionTracker

from .process_tree import isolate_worker, kill_group
from .progress import ProgressBuffer


@dataclass(frozen=True)
class Message:
    generation: int
    kind: str
    job_id: str = ""
    attempt: int = 0
    data: Any = None


class Connection(Protocol):
    """Operations common to Windows PipeConnection and POSIX Connection."""

    def send(self, obj: Message) -> None: ...
    def recv(self) -> Message: ...
    def poll(self, timeout: float | None = 0.0) -> bool: ...
    def close(self) -> None: ...


def _operation(resources: Resources, command: str, profile: ProviderProfile | None):
    if command == "test" and profile:
        return test_profile(profile, resources)
    if command == "clear":
        resources.cache.clear()
        return {"cache_epoch": resources.cache.invalidate()}
    if command == "stats":
        return resources.cache.stats()
    if command == "vacuum":
        resources.cache.maintain(vacuum=True)
        return resources.cache.stats()
    raise ValueError("Unknown worker operation")


def _run_job(
    job: Execution,
    model,
    resources: Resources,
    tracker: JobExecutionTracker,
    progress: ProgressBuffer,
) -> Result:
    from pdftrans.engine.babeldoc.runner import execute

    # Files can change after enqueueing, even without a size change. Check
    # the upload digests here, outside the service lock and before any HTTP.
    paths = (job.source, job.glossary) if job.glossary else (job.source,)
    try:
        for path, expected in zip(paths, job.input_hashes, strict=True):
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1 << 20):
                    if tracker.cancel_event.is_set():
                        return Result(status="cancelled")
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                return Result(status="failed", error="inputs_missing")
    except (OSError, ValueError):
        return Result(status="failed", error="inputs_missing")
    return execute(job, model, resources, tracker, progress.put)


class _WorkerJob:
    """Per-attempt callbacks live until the supervisor acknowledges publication."""

    def __init__(self, msg: Message, executor: ThreadPoolExecutor, model, resources: Resources):
        self.command = msg
        self.executor = executor
        self.cleanup: Future[tuple[int, bool]] | None = None
        self._changed = threading.Event()
        self.tracker = JobExecutionTracker(notify=self._changed.set)
        self._progress = ProgressBuffer()
        self._last_stage = ""
        self._last_progress = 0.0
        self._pending: JobEvent | None = None
        self.task: Future[Result] | None = executor.submit(
            _run_job, msg.data, model, resources, self.tracker, self._progress
        )

    def _send_progress(self, connection: Connection, event: JobEvent) -> None:
        connection.send(replace(self.command, kind="progress", data=event))
        self._last_progress = time.monotonic()
        self._last_stage = event.stage
        self._pending = None

    def poll(self, connection: Connection) -> None:
        if self.task is None:
            return
        # Observe completion before draining. A final 401 must reach the
        # supervisor before the result, even when a cancellation is pending.
        finished = self.task.done()
        for event in self._progress.drain():
            self._pending = event
            if event.stage != self._last_stage:
                self._send_progress(connection, event)
        if self._pending and time.monotonic() - self._last_progress >= 0.2:
            self._send_progress(connection, self._pending)
        if self._changed.is_set() or finished:
            self._changed.clear()
            connection.send(replace(self.command, kind="usage", data=self.tracker.report()))
        if finished:
            connection.send(replace(self.command, kind="result", data=self.task.result()))
            self.task = None

    def _release(self, resources: Resources) -> tuple[int, bool]:
        from pdftrans.engine.babeldoc.assets import model_loads, release_document_memory

        pending = False
        try:
            remove_attempt(self.command.data.paths)
        except OSError:
            pending = True
        resources.idle()
        release_document_memory()
        return model_loads(), pending

    def handle_control(self, msg: Message, resources: Resources) -> None:
        if msg.job_id != self.command.job_id or msg.attempt != self.command.attempt:
            return
        if msg.kind == "cancel":
            self.tracker.cancel()
        elif msg.kind == "release" and self.task is None and self.cleanup is None:
            # Serialize maintenance with documents, but keep the control pipe responsive.
            self.cleanup = self.executor.submit(self._release, resources)

    def advance(self, connection: Connection) -> bool:
        self.poll(connection)
        if self.cleanup is None or not self.cleanup.done():
            return False
        connection.send(replace(self.command, kind="idle", data=self.cleanup.result()))
        return True


def _send_replies(connection: Connection, generation: int, operations: dict[str, Future]) -> None:
    for key, task in list(operations.items()):
        if task.done():
            data = {"error": "operation_failed"} if task.exception() else task.result()
            connection.send(Message(generation, "reply", key, data=data))
            del operations[key]


def _serve(
    connection: Connection,
    generation: int,
    model,
    resources: Resources,
    jobs: ThreadPoolExecutor,
    admin: ThreadPoolExecutor,
) -> None:
    operations: dict[str, Future] = {}
    current: _WorkerJob | None = None
    try:
        while True:
            if connection.poll(0.015 if current or operations else None):
                msg: Message = connection.recv()
                if msg.generation != generation:
                    continue
                if msg.kind == "stop":
                    return
                if msg.kind == "run" and current is None:
                    current = _WorkerJob(msg, jobs, model, resources)
                elif msg.kind in {"test", "clear", "stats", "vacuum"}:
                    operations[msg.job_id] = admin.submit(_operation, resources, msg.kind, msg.data)
                elif current:
                    current.handle_control(msg, resources)
            _send_replies(connection, generation, operations)
            if current and current.advance(connection):
                current = None
    finally:
        if current:
            current.tracker.cancel()


def _worker(connection: Connection, generation: int, cache: Path, target: int):
    isolate_worker()
    from pdftrans.engine.babeldoc.assets import diagnostics, load_model

    with contextlib.closing(connection), contextlib.suppress(EOFError, BrokenPipeError):
        connection.send(Message(generation, "isolated"))
        try:
            model = load_model()
            info = diagnostics(model=model)
        except Exception as exc:
            connection.send(Message(generation, "startup_failed", data=type(exc).__name__))
            return
        info["pid"] = os.getpid()
        connection.send(Message(generation, "ready", data=info))
        # Reserve one of the three threads for the document. Profile tests
        # can be slow, but must share the same connections, quota and cache.
        with (
            contextlib.closing(Resources(cache, target)) as resources,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdftrans-job") as jobs,
        ):
            admin = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdftrans-admin")
            try:
                _serve(connection, generation, model, resources, jobs, admin)
            finally:
                # Never start queued profile tests after the control pipe has gone away.
                admin.shutdown(cancel_futures=True)


class SingleWarmWorker:
    """Owned and serialized by JobManager. No queue or pipe survives a replacement."""

    def __init__(self, cache: Path, target: int):
        self.cache = cache
        self.target = target
        self.generation = 0
        self.ready = False
        self.idle = False
        self.isolated = False
        self.info: dict[str, Any] = {}
        self.started = 0.0
        self._process: Any = None
        self._connection: Connection | None = None

    def start(self):
        self.generation += 1
        started = time.monotonic()
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        try:
            process = ctx.Process(
                target=_worker,
                args=(child, self.generation, self.cache, self.target),
                name=f"pdftrans-worker-{self.generation}",
                daemon=False,
            )
            process.start()
        except BaseException:
            parent.close()
            raise
        finally:
            child.close()
        self._connection, self._process, self.started = parent, process, started

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.is_alive()

    def messages(self):
        link = self._connection
        while link is self._connection and link and link.poll():
            msg: Message = link.recv()
            if msg.generation != self.generation:
                continue
            if msg.kind == "isolated":
                self.isolated = True
            if msg.kind == "ready":
                self.ready = self.idle = True
                self.info = {**msg.data, "startup_sec": round(time.monotonic() - self.started, 3)}
            yield msg

    def send(self, kind: str, job_id: str = "", attempt: int = 0, data=None):
        if self._connection is None:
            raise BrokenPipeError
        self._connection.send(Message(self.generation, kind, job_id, attempt, data))
        if kind == "run":
            self.idle = False

    def stop(self, *, force: bool = False):
        if self._process is not None:
            if not force and self.alive:
                with contextlib.suppress(OSError):
                    self.send("stop")
                self._process.join(3)
            if self._connection:
                self._connection.close()
            self._connection = None
            if self.isolated:
                kill_group(self._process.pid)
            if self.alive:
                with contextlib.suppress(ProcessLookupError):
                    self._process.kill()
            self._process.join(5)
            self._process.close()
        self._process = None
        self.started = 0.0
        self.ready = self.idle = self.isolated = False
        self.info = {}
