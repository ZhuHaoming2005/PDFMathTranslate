"""Service coordinator. State transitions and publication are serialized here."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import BinaryIO

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.config.store import ProfileManager
from pdftrans.engine.models import TERMINAL, Execution, JobWarning, Result, Status
from pdftrans.storage.inputs import save_inputs, valid_inputs
from pdftrans.storage.state_db import Conflict, Job, JobInfo, StateDB
from pdftrans.storage.workspace import WorkspaceStore, remove_attempt
from pdftrans.translators.types import UsageBreakdown

from .event_bus import EventBus
from .worker_pool import Message, SingleWarmWorker

logger = logging.getLogger(__name__)


class Expired(Exception):
    pass


type ProfileSnapshot = dict[str, dict[str, str | None]]


def _profile_revision(job_id: str, profiles: ProfileSnapshot) -> str:
    data = json.dumps([job_id, profiles], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


class ProfileChanged(Conflict):
    def __init__(self, source: Job, current: ProfileSnapshot):
        self.previous = source.profiles
        self.current = current
        self.revision = _profile_revision(source.id, current)
        super().__init__("profile_changed")


class WorkerUnavailable(Exception):
    """No valid acknowledgement arrived from the worker."""


def _request_settings(profile: ProviderProfile) -> dict[str, str | None]:
    # Bind generation and context settings to the job, not to the translation
    # cache key. Credentials, live quotas and transport remain operational.
    options = profile.options.model_dump(exclude={"http2"}, exclude_none=True)
    return {
        **profile.identity(),
        "preset": profile.preset,
        **{k: str(v) for k, v in options.items()},
    }


def _snapshot(options: JobOptions, main: ProviderProfile, term: ProviderProfile) -> ProfileSnapshot:
    profiles = {"main": _request_settings(main)}
    if options.extract_terms:
        profiles["term"] = _request_settings(term)
    return profiles


def _retry_digest(job_id: str) -> str:
    # A retry references an immutable upload and options. Prefix the source ID
    # to distinguish this operation from an upload's hexadecimal content digest.
    return f"retry:{job_id}"


def _review_retry(
    source: Job, current: ProfileSnapshot, confirmed: bool, revision: str | None
) -> list[JobWarning]:
    changed = source.profiles != current
    if confirmed:
        # Even reverting to the original config invalidates an open dialog.
        if revision != _profile_revision(source.id, current):
            raise ProfileChanged(source, current)
    elif changed or revision is not None:
        raise ProfileChanged(source, current)
    return [JobWarning(code="profile_changed")] if changed else []


class JobManager:
    CANCEL_GRACE = 3.0
    RELEASE_TIMEOUT = 120.0

    def __init__(self, profiles: ProfileManager, workspace: WorkspaceStore, cache_path: Path):
        self.profiles = profiles
        self.workspace = workspace
        self.worker = SingleWarmWorker(cache_path, profiles.config.app.cache_target_bytes)
        self.db: StateDB
        self.events: EventBus
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._release_until: float | None = None
        self._thread: threading.Thread | None = None
        self._active: str | None = None
        self._cancel_until: float | None = None
        self._usage = UsageBreakdown()
        self._fatal: str | None = None
        self._calls: dict[str, Future] = {}
        self._vacuum_id: str | None = None
        self._last_gc = 0.0
        self._cleanup_lock = threading.Lock()
        self._pending_deletions: set[str] = set()
        self._pending_attempts: set[tuple[str, int]] = set()
        self._restart_after = 0.0
        self._last_progress = 0.0
        self.worker_error: str | None = None

    def start(self, *, dispatch: bool = True):
        self.workspace.acquire()
        try:
            self.db = StateDB(self.workspace.root / "state.db")
            self.events = EventBus(self.db)
            self._recover()
            self.collect()
            if dispatch:
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._supervise, name="job-manager", daemon=True
                )
                self._thread.start()
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            self.workspace.close()
            raise

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join()
        with self._lock:
            self.worker.stop()
            self._lost("service_stopped")
            self.db.close()
            self.workspace.close()

    def _recover(self):
        inputs = set()
        committed = set()
        for job in self.db.retained_jobs():
            inputs.add(job.id)
            if job.status in {"running", "cancelling"}:
                self._terminal(job, "interrupted", error="service_interrupted")
            elif job.status == "queued":
                if not valid_inputs(self.workspace.inputs(job.id), job, verify_hash=True):
                    self._terminal(job, "failed", error="inputs_missing")
            elif job.status == "completed":
                directory = self.workspace.artifacts(job.id, job.attempt)
                committed.add(directory)
                missing = not self.workspace.validate_manifest(directory, job.manifest)
                if job.artifacts_missing != missing:
                    self._change(job, artifacts_missing=missing)
        self.workspace.reconcile(inputs, committed)

    def _change(self, job: Job, **changes) -> Job:
        updated = self.db.update(job, **changes)
        self.events.publish(job.id)
        return updated

    def _terminal(self, job: Job, status: Status, **changes) -> Job:
        if job.status in TERMINAL or status not in TERMINAL:
            raise Conflict("already_terminal")
        ttl = self.profiles.config.app.workspace_retention_days * 86400
        return self._change(job, status=status, expires_at=time.time() + ttl, **changes)

    def submit(
        self,
        source: BinaryIO,
        filename: str,
        options: JobOptions,
        glossary: BinaryIO | None = None,
        *,
        batch_id: str | None = None,
        scope: str = "local",
        key: str | None = None,
        retry_source: Job | None = None,
        confirm_change: bool = False,
        expected_profile_revision: str | None = None,
    ) -> Job:
        config = self.profiles.config
        main, term = config.resolve(options)
        profiles = _snapshot(options, main, term)
        warnings = (
            _review_retry(retry_source, profiles, confirm_change, expected_profile_revision)
            if retry_source
            else []
        )
        if key is not None and (not key.strip() or len(key) > 200):
            raise ValueError("invalid_idempotency_key")
        if batch_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", batch_id):
            raise ValueError("invalid_batch_id")
        job_id = uuid.uuid4().hex
        folder = self.workspace.inputs(job_id)
        folder.mkdir()
        committed = False
        try:
            inputs, digest = save_inputs(folder, source, glossary, config.app, options)
            if retry_source:
                if inputs != retry_source.input_manifest:
                    raise Expired
                digest = _retry_digest(retry_source.id)
            clean_name = Path(filename.replace("\\", "/")).name[:240]
            job = Job(
                id=job_id,
                filename=clean_name or "document.pdf",
                options=options,
                profiles=profiles,
                batch_id=batch_id,
                has_glossary=glossary is not None,
                input_manifest=inputs,
                retry_of=retry_source.id if retry_source else None,
                warnings=warnings,
            )
            with self._lock:
                existing = self.db.by_key(scope, key, digest)
                if existing:
                    return existing
                # Keep profile edits out of the retry commit, not the file copy.
                with (
                    self.profiles.locked_config()
                    if retry_source
                    else contextlib.nullcontext(config) as latest
                ):
                    if retry_source and latest is not config:
                        current = _snapshot(options, *latest.resolve(options))
                        if current != profiles:
                            raise ProfileChanged(retry_source, current)
                    self.db.insert(job, scope, key, digest)
                committed = True
                self._wake.set()
                self.events.publish(job_id)
                return job
        finally:
            if not committed:
                shutil.rmtree(folder, ignore_errors=True)

    def cancel(self, job_id: str) -> Job:
        with self._lock:
            job = self.db.get(job_id)
            if job.status == "queued":
                return self._terminal(job, "cancelled")
            if job.status == "running":
                job = self._change(job, status="cancelling")
                self._cancel_until = time.monotonic() + self.CANCEL_GRACE
                if self.worker.alive:
                    with contextlib.suppress(OSError):
                        self.worker.send("cancel", job.id, job.attempt)
            return job

    def retry(
        self,
        job_id: str,
        *,
        confirm_change: bool = False,
        expected_profile_revision: str | None = None,
        scope: str = "local",
        key: str | None = None,
    ) -> Job:
        with self._lock:
            job = self.db.get(job_id)
            # Recover a lost acknowledgement before re-copying a large PDF or
            # checking its TTL. submit() repeats the check at the commit boundary.
            if existing := self.db.by_key(scope, key, _retry_digest(job.id)):
                return existing
            if job.status not in TERMINAL:
                raise Conflict("job_active")
            if self._expired(job) or not valid_inputs(self.workspace.inputs(job.id), job):
                raise Expired
            self.workspace.lease(job_id)
        try:
            folder = self.workspace.inputs(job_id)
            with contextlib.ExitStack() as stack:
                pdf = stack.enter_context((folder / "source.pdf").open("rb"))
                csv = (
                    stack.enter_context((folder / "terms.csv").open("rb"))
                    if job.has_glossary
                    else None
                )
                return self.submit(
                    pdf,
                    job.filename,
                    job.options,
                    csv,
                    batch_id=job.batch_id,
                    scope=scope,
                    key=key,
                    retry_source=job,
                    confirm_change=confirm_change,
                    expected_profile_revision=expected_profile_revision,
                )
        except FileNotFoundError as exc:
            raise Expired from exc
        finally:
            self.workspace.release(job_id, 0)

    def _expired(self, job: JobInfo) -> bool:
        return job.expired or (
            job.expires_at is not None
            and job.expires_at <= time.time()
            and not self.workspace.busy(job.id)
        )

    def available(self, job: Job) -> bool:
        return (
            job.status == "completed"
            and not job.artifacts_missing
            and bool(job.manifest)
            and not self._expired(job)
        )

    def download(self, job_id: str, kind: str) -> Path:
        return self.lease_artifact(job_id, kind)[1]

    def lease_artifact(self, job_id: str, kind: str) -> tuple[JobInfo, Path]:
        """Validate the snapshot and lease its file under the publication lock."""
        with self._lock:
            job = self.db.file_info(job_id)
            if self._expired(job):
                raise Expired
            if job.status != "completed" or job.artifacts_missing or not job.manifest:
                raise KeyError(kind)
            if kind == "source":
                original = next((a for a in job.input_manifest if a.filename == "source.pdf"), None)
                if original is None:
                    raise KeyError(kind)
                path = self.workspace.inputs(job.id) / original.filename
                size = original.size
            else:
                item = next((a for a in job.manifest if a.kind == kind), None)
                if item is None:
                    raise KeyError(kind)
                path = self.workspace.artifacts(job.id, job.attempt) / item.filename
                size = item.size
            if (
                not path.is_file()
                or path.is_symlink()
                or path.parent.is_symlink()
                or path.stat().st_size != size
            ):
                raise KeyError(kind)
            self.workspace.lease(job.id)
            return job, path

    def delete(self, job_id: str) -> bool:
        """Revoke access atomically, then remove files outside the dispatch lock."""
        with self._cleanup_lock:
            with self._lock:
                job = self.db.get(job_id)
                if job.status not in TERMINAL:
                    raise Conflict("job_active")
                if self._active == job_id or self.workspace.busy(job_id):
                    raise Conflict("job_busy")
                self.db.delete(job)
                self.events.publish(job_id)
            return self._remove_files(job_id)

    def _remove_files(self, job_id: str) -> bool:
        try:
            self.workspace.delete(job_id)
        except OSError:
            self._pending_deletions.add(job_id)
            logger.warning("Will retry workspace cleanup for job %s", job_id)
            return False
        self._pending_deletions.discard(job_id)
        return True

    def collect(self):
        with self._cleanup_lock:
            self._collect()

    def _collect(self):
        self._last_gc = time.monotonic()
        for job_id in self.db.due(time.time()):
            with self._lock:
                job = self.db.get(job_id)
                if job.status in TERMINAL and not job.expired and self._expired(job):
                    self._change(job, expired=True, input_manifest=[], manifest=[], page_map=[])
                    self._pending_deletions.add(job.id)
        # Expired jobs cannot acquire another lease. Avoid holding the dispatch
        # lock during removal, and retry a temporarily busy file on the next pass.
        for job_id in self._pending_deletions.copy():
            self._remove_files(job_id)
        for job_id, attempt in self._pending_attempts.copy():
            self._clean_attempt(job_id, attempt)

    def _clean_attempt(self, job_id: str, attempt: int):
        try:
            remove_attempt(self.workspace.paths(job_id, attempt))
        except OSError:
            # A PDF helper may still be relinquishing a file on Windows. Losing
            # a cleanup attempt must not terminate the supervision thread.
            self._pending_attempts.add((job_id, attempt))
        else:
            self._pending_attempts.discard((job_id, attempt))

    def operation(
        self, name: str, profile: ProviderProfile | None = None, *, timeout: float = 200
    ) -> dict[str, object]:
        request_id = uuid.uuid4().hex
        future: Future = Future()
        with self._lock:
            if not self.worker.ready:
                raise Conflict("worker_not_ready")
            if name == "vacuum" and not self.worker.idle:
                raise Conflict("worker_busy")
            try:
                self.worker.send(name, request_id, data=profile)
            except (OSError, EOFError) as exc:
                raise WorkerUnavailable("worker_lost") from exc
            self._calls[request_id] = future
            self._wake.set()
            if name == "vacuum":
                self._vacuum_id = request_id
                self.worker.idle = False
        try:
            response = future.result(timeout=timeout)
            if (
                not isinstance(response, dict)
                or response.get("error") == "operation_failed"
                or (name == "clear" and type(response.get("cache_epoch")) is not int)
            ):
                raise WorkerUnavailable("operation_failed")
            return response
        finally:
            with self._lock:
                self._calls.pop(request_id, None)

    def _dispatch(self):
        if not self.worker.idle or self._active:
            return
        queue = self.db.jobs("queued", limit=1)
        if not queue:
            return
        job = queue[0]
        self._wake.set()  # Check the next queued job promptly if this one is invalid.
        try:
            main, term = self.profiles.config.resolve(job.options)
        except ValueError:
            self._terminal(job, "failed", error="profile_unavailable")
            return
        if job.profiles != _snapshot(job.options, main, term):
            self._terminal(job, "failed", error="profile_changed")
            return
        if not valid_inputs(self.workspace.inputs(job.id), job):
            self._terminal(job, "failed", error="inputs_missing")
            return
        folder = self.workspace.inputs(job.id)
        execution = Execution(
            folder / "source.pdf",
            folder / "terms.csv" if job.has_glossary else None,
            self.workspace.paths(job.id, job.attempt),
            job.options,
            main,
            term,
            input_hashes=tuple(item.sha256 for item in job.input_manifest),
        )
        job = self._change(job, status="running", generation=self.worker.generation)
        self._active = job.id
        self._last_progress = 0
        self._usage = UsageBreakdown()
        self._fatal = None
        self.worker.send("run", job.id, job.attempt, execution)

    def _finish(self, job: Job, result: Result):
        self._cancel_until = None
        if self._fatal:
            self._terminal(job, "failed", error=self._fatal, usage=result.usage)
        elif job.status == "cancelling":
            self._terminal(job, "cancelled", usage=result.usage)
        elif result.status != "completed":
            self._terminal(
                job,
                result.status,
                error=result.error,
                usage=result.usage,
                warnings=job.warnings + result.warnings,
                summary=result.summary,
            )
        elif job.status == "running":
            directory = self.workspace.publish(job.id, job.attempt, result.manifest)
            try:
                # DB commit and wakeup are deliberately separated. Only a failed commit
                # can invalidate the just-renamed directory.
                ttl = self.profiles.config.app.workspace_retention_days * 86400
                self.db.update(
                    job,
                    status="completed",
                    progress=100.0,
                    stage="",
                    expires_at=time.time() + ttl,
                    usage=result.usage,
                    summary=result.summary,
                    warnings=job.warnings + result.warnings,
                    manifest=result.manifest,
                    page_map=result.page_map,
                )
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            self.events.publish(job.id)

    def _reply(self, msg: Message):
        # A timed-out HTTP caller can leave VACUUM running on the worker.
        if msg.job_id == self._vacuum_id:
            self._vacuum_id = None
            self.worker.idle = True
        future = self._calls.get(msg.job_id)
        if future and not future.done():
            future.set_result(msg.data)

    def _result(self, job: Job, result: Result):
        try:
            self._finish(job, result)
        except Exception:
            # A lost wakeup after commit must not turn a completed job into a failure.
            current = self.db.get(job.id)
            if current.status not in TERMINAL:
                self._terminal(
                    current,
                    "failed",
                    error="publication_failed",
                    usage=result.usage,
                    summary=result.summary,
                    warnings=current.warnings + result.warnings,
                )
        self.worker.send("release", job.id, job.attempt)
        self._release_until = time.monotonic() + self.RELEASE_TIMEOUT

    def _message(self, msg: Message):
        if msg.generation != self.worker.generation:
            return
        if msg.kind == "reply":
            self._reply(msg)
            return
        if msg.kind == "startup_failed":
            self.worker_error = f"model_unavailable ({msg.data})"
            self._restart_after = time.monotonic() + 15
            for job in self.db.jobs("queued"):
                self._terminal(job, "failed", error="model_unavailable")
            return
        if msg.kind == "ready":
            self.worker_error = None
            return
        if not self._active or msg.job_id != self._active:
            return
        job = self.db.get(self._active)
        if (job.attempt, job.generation) != (msg.attempt, msg.generation):
            return
        self._job_event(job, msg)

    def _job_event(self, job: Job, msg: Message):
        """Only an idle acknowledgement can advance a committed attempt."""
        if job.status not in {"running", "cancelling"}:
            if msg.kind == "idle" and job.status in TERMINAL:
                self._active = None
                self._release_until = None
                loads, pending = msg.data
                if pending:
                    self._pending_attempts.add((job.id, job.attempt))
                self.worker.info["model_loads"] = loads
                self.worker.idle = True
            return
        if msg.kind == "usage":
            self._usage, fatal = msg.data
            if fatal and self._fatal is None:
                self._fatal = fatal
                if self._cancel_until is None:
                    self._cancel_until = time.monotonic() + self.CANCEL_GRACE
        elif msg.kind == "progress":
            event = msg.data
            now = time.monotonic()
            if event.stage != job.stage or now - self._last_progress > 0.75:
                self._change(
                    job,
                    stage=event.stage,
                    progress=max(job.progress, event.progress),
                    usage=self._usage,
                )
                self._last_progress = now
        elif msg.kind == "result":
            self._result(job, msg.data)

    def _lost(self, reason: str):
        self._release_until = None
        self._vacuum_id = None
        for future in self._calls.values():
            if not future.done():
                future.set_exception(WorkerUnavailable(reason))
        self._calls.clear()
        if self._active:
            job = self.db.get(self._active)
            if job.status not in TERMINAL:
                if self._fatal:
                    self._terminal(job, "failed", error=self._fatal, usage=self._usage)
                elif job.status == "cancelling":
                    self._terminal(job, "cancelled", usage=self._usage)
                else:
                    self._terminal(job, "interrupted", error=reason, usage=self._usage)
            self._clean_attempt(job.id, job.attempt)
        self._active = None
        self._cancel_until = None

    def _reset_worker(self):
        # Respect a longer model backoff. An OS spawn failure also needs a
        # pause, while an already warmed worker can be replaced immediately.
        if not self.worker.ready:
            self._restart_after = max(self._restart_after, time.monotonic() + 1)
        self.worker.stop(force=True)
        self._lost("worker_lost")

    def _tick(self):
        if not self.worker.started:
            if time.monotonic() < self._restart_after:
                return
            if self._active:
                # Retry finalization after a temporary state database failure.
                self._lost("worker_lost")
            self.worker.start()
        for message in self.worker.messages():
            self._message(message)
        now = time.monotonic()
        if not self.worker.alive or any(
            deadline is not None and now >= deadline
            for deadline in (self._cancel_until, self._release_until)
        ):
            self._reset_worker()
        elif self.worker.ready:
            self._dispatch()

    def _supervise(self):
        delay = 0.0
        while True:
            self._wake.wait(delay)
            self._wake.clear()
            if self._stop.is_set():
                return
            delay = 0.025
            if time.monotonic() - self._last_gc > 60:
                try:
                    self.collect()
                except Exception:
                    logger.exception("Workspace cleanup error")
            with self._lock:
                try:
                    self._tick()
                    if self.worker.idle and not self._calls and not self._active:
                        # New submissions, operations and shutdown wake us immediately.
                        # Periodically check liveness and collect expired workspaces.
                        delay = 2.0
                except Exception as exc:
                    if not isinstance(exc, (EOFError, OSError)):
                        logger.exception("Worker supervision error")
                        self._restart_after = max(self._restart_after, time.monotonic() + 1)
                    try:
                        self._reset_worker()
                    except Exception:
                        logger.exception("Worker recovery deferred")
