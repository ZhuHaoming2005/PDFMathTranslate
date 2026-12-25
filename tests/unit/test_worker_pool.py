"""Exercise the worker control pipe without loading a native model."""

import multiprocessing as mp
import threading
from types import SimpleNamespace

import pytest

from pdftrans.engine.babeldoc import assets
from pdftrans.engine.models import AttemptPaths, JobEvent, Result
from pdftrans.runtime import worker_pool
from pdftrans.runtime.worker_pool import Message
from pdftrans.translators.types import TranslationError


def test_spawn_failure_closes_both_pipe_ends_and_leaves_worker_stopped(tmp_path, monkeypatch):
    parent, child = mp.Pipe()

    def fail():
        raise OSError("cannot spawn")

    context = SimpleNamespace(
        Pipe=lambda: (parent, child), Process=lambda **kwargs: SimpleNamespace(start=fail)
    )
    monkeypatch.setattr(worker_pool.mp, "get_context", lambda _: context)
    worker = worker_pool.SingleWarmWorker(tmp_path / "cache", 1024)
    with pytest.raises(OSError, match="cannot spawn"):
        worker.start()
    assert parent.closed and child.closed
    assert not worker.started and not worker.alive


def test_profile_checks_cannot_starve_pdf_and_result_waits_for_release(tmp_path, monkeypatch):
    parent, child = mp.Pipe()
    unblock = threading.Event()
    started = threading.Event()
    paths = AttemptPaths(*(tmp_path / name for name in ("work", "captures", "staging")))

    def operation(*args):
        assert unblock.wait(10)
        return {}

    def translate(job, model, resources, tracker, progress):
        paths.create()
        progress.put(JobEvent(type="progress", stage="first", progress=1))
        tracker.fail(TranslationError("401", fatal=True))
        started.set()
        return Result(status="failed", error="401")

    def receive(kind):
        assert parent.poll(5), f"missing {kind}"
        message = parent.recv()
        assert (message.generation, message.kind) == (1, kind)
        return message

    monkeypatch.setattr(worker_pool, "isolate_worker", lambda: None)
    monkeypatch.setattr(worker_pool, "_operation", operation)
    monkeypatch.setattr(worker_pool, "_run_job", translate)
    monkeypatch.setattr(assets, "load_model", object)
    monkeypatch.setattr(assets, "diagnostics", lambda model: {})
    monkeypatch.setattr(assets, "release_document_memory", lambda: None)
    worker = threading.Thread(
        target=worker_pool._worker, args=(child, 1, tmp_path / "cache", 1024), daemon=True
    )
    worker.start()
    try:
        receive("isolated")
        receive("ready")
        for i in range(3):
            parent.send(Message(1, "test", str(i)))
        parent.send(Message(1, "run", "pdf", 1, SimpleNamespace(paths=paths)))
        assert started.wait(2), "profile checks took all the translation threads"
        messages = []
        while not messages or messages[-1].kind != "result":
            assert parent.poll(5)
            messages.append(parent.recv())
        assert [m.data.stage for m in messages if m.kind == "progress"] == ["first"]
        assert messages[-2].kind == "usage" and messages[-2].data[1] == "401"
        assert messages[-1].data.error == "401"
        assert paths.staging.exists()
        parent.send(Message(1, "release", "pdf", 2))
        parent.send(Message(1, "release", "pdf", 1))
        assert receive("idle").job_id == "pdf"
        assert not any(p.exists() for p in (paths.work, paths.captures, paths.staging))
    finally:
        parent.send(Message(1, "stop"))
        unblock.set()
        worker.join(10)
        parent.close()
        assert not worker.is_alive()


def test_release_defers_locked_files_and_keeps_control_pipe_responsive(tmp_path, monkeypatch):
    parent, child = mp.Pipe()
    maintenance = threading.Event()
    resume = threading.Event()

    def blocked(self):
        maintenance.set()
        assert resume.wait(10)

    def locked(paths):
        raise PermissionError("file still open")

    def receive(kind):
        assert parent.poll(5), f"missing {kind}"
        msg = parent.recv()
        assert msg.kind == kind
        return msg

    monkeypatch.setattr(worker_pool, "isolate_worker", lambda: None)
    monkeypatch.setattr(worker_pool, "_run_job", lambda *_: Result(status="failed"))
    monkeypatch.setattr(worker_pool, "remove_attempt", locked)
    monkeypatch.setattr(worker_pool.Resources, "idle", blocked)
    monkeypatch.setattr(assets, "load_model", object)
    monkeypatch.setattr(assets, "diagnostics", lambda model: {})
    monkeypatch.setattr(assets, "release_document_memory", lambda: None)
    worker = threading.Thread(
        target=worker_pool._worker, args=(child, 1, tmp_path / "cache", 1024), daemon=True
    )
    worker.start()
    try:
        receive("isolated")
        receive("ready")
        parent.send(Message(1, "run", "pdf", 1, SimpleNamespace(paths=None)))
        receive("usage")
        receive("result")
        parent.send(Message(1, "release", "pdf", 1))
        assert maintenance.wait(3)
        parent.send(Message(1, "stats", "stats-id"))
        assert receive("reply").job_id == "stats-id"
        resume.set()
        assert receive("idle").data[1] is True
        assert worker.is_alive()
    finally:
        resume.set()
        parent.send(Message(1, "stop"))
        worker.join(10)
        parent.close()
        assert not worker.is_alive()
