import asyncio
import threading

from pdftrans import AppConfig, JobOptions, ProviderProfile, translate, translate_stream
from pdftrans.engine.models import Artifact, JobEvent, Result
from pdftrans.sdk import assets, runner


def config():
    return AppConfig(profiles={"demo": ProviderProfile(preset="ollama")})


def test_progress_bursts_are_bounded_before_notifying_consumer():
    from pdftrans.runtime.progress import ProgressBuffer

    notifications = []
    buffer = ProgressBuffer(lambda: notifications.append(True))
    for i in range(10000):
        buffer.put(JobEvent(type="progress", stage="running", progress=i / 100))
    assert [e.progress for e in buffer.drain()] == [99.99]
    for i in range(1000):
        buffer.put(JobEvent(type="progress", stage=str(i)))
    events = buffer.drain()
    assert len(events) == 64 and events[-1].stage == "999"
    assert len(notifications) == 2


def test_slow_async_reader_still_gets_the_final_result(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "load_model", object)
    done = threading.Event()

    def run(job, model, resources, tracker, emit):
        for i in range(2000):
            emit(JobEvent(type="progress", stage="large file", progress=i / 20))
        done.set()
        return Result(status="failed", error="partial_failure")

    monkeypatch.setattr(runner, "execute", run)

    async def read():
        stream = translate_stream(
            "x.pdf", output_dir=tmp_path, config=config(), options={"profile": "demo"}
        )
        events = [await anext(stream)]
        assert await asyncio.to_thread(done.wait, 5)
        events.extend([e async for e in stream])
        assert events[-2].progress == 99.95
        assert events[-1].type == "result" and events[-1].result.error == "partial_failure"
        assert len(events) <= 4

    asyncio.run(asyncio.wait_for(read(), timeout=10))


def test_async_close_requests_cancellation_and_joins(tmp_path, monkeypatch):
    stopped = threading.Event()
    monkeypatch.setattr(assets, "load_model", object)

    def wait(job, model, resources, tracker, emit):
        job.paths.create()
        emit(JobEvent(type="progress", stage="running"))
        assert tracker.cancel_event.wait(5)
        stopped.set()
        return Result(status="cancelled")

    monkeypatch.setattr(runner, "execute", wait)

    async def early_close():
        events = translate_stream(
            tmp_path / "x.pdf",
            output_dir=tmp_path,
            options=JobOptions(profile="demo"),
            config=config(),
        )
        async for event in events:
            if event.stage == "running":
                break
        await events.aclose()
        assert stopped.is_set()

    asyncio.run(early_close())
    assert not list(tmp_path.iterdir())


def test_direct_no_state_db_and_no_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "load_model", object)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    def execute(job, model, resources, tracker, emit):
        job.paths.create()
        (job.paths.staging / "dual.pdf").write_bytes(b"new")
        return Result(
            status="completed", manifest=[Artifact(kind="dual", filename="dual.pdf", size=3)]
        )

    monkeypatch.setattr(runner, "execute", execute)
    (tmp_path / "book.dual.pdf").write_bytes(b"old")
    result = translate(
        "book.pdf", output_dir=tmp_path, options={"profile": "demo"}, config=config()
    )
    assert result.manifest[0].filename == "book-1.dual.pdf"
    assert (tmp_path / "book.dual.pdf").read_bytes() == b"old"
    assert (tmp_path / "book-1.dual.pdf").read_bytes() == b"new"
    assert not list(tmp_path.rglob("state.db"))
    assert not list(tmp_path.glob(".pdftrans-*"))


def test_batch_runner_trims_document_buffers_without_reloading_model(tmp_path, monkeypatch):
    from pdftrans.sdk import DirectRunner

    models = []
    released = []
    monkeypatch.setattr(assets, "load_model", object)
    monkeypatch.setattr(assets, "release_document_memory", lambda: released.append(True))

    def execute(job, model, *_):
        models.append(model)
        return Result(status="failed", error="invalid_pdf")

    monkeypatch.setattr(runner, "execute", execute)
    with DirectRunner(config(), release_memory=True) as batch:
        for _ in range(2):
            batch.run("book.pdf", output_dir=tmp_path, options={"profile": "demo"})
    assert models[0] is models[1] and len(released) == 2
    translate("book.pdf", output_dir=tmp_path, options={"profile": "demo"}, config=config())
    assert len(released) == 2


def test_outputs_use_one_suffix_and_roll_back_together(tmp_path, monkeypatch):
    import pytest

    from pdftrans.storage import outputs
    from pdftrans.translators.types import Cancelled

    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "x.dual.pdf").write_bytes(b"keep")
    source = tmp_path / "file"
    source.write_bytes(b"new")
    files = [
        (Artifact(kind=kind, filename=f"{kind}.pdf", size=3), source) for kind in ("mono", "dual")
    ]
    # Force the exclusive-copy fallback, e.g. a filesystem without links.
    monkeypatch.setattr(outputs.os, "link", lambda *_: (_ for _ in ()).throw(OSError()))
    result = outputs.publish_outputs(files, folder, "x")
    assert [item.filename for item in result] == ["x-1.mono.pdf", "x-1.dual.pdf"]
    assert (folder / "x.dual.pdf").read_bytes() == b"keep"
    assert not (folder / "x.mono.pdf").exists()

    def cancel_after_first():
        if (folder / "second.mono.pdf").exists():
            raise Cancelled()

    with pytest.raises(Cancelled):
        outputs.publish_outputs(files, folder, "second", check=cancel_after_first)
    assert not list(folder.glob("second*"))
    assert len(list(folder.iterdir())) == 3
    with pytest.raises(ValueError, match="duplicate"):
        outputs.publish_outputs(files * 2, folder, "duplicate")


def test_multibyte_basename_keeps_shared_suffix_and_extension(tmp_path):
    from pdftrans.storage.outputs import publish_outputs

    source = tmp_path / "file"
    source.write_bytes(b"new")
    files = [
        (Artifact(kind=kind, filename=kind, size=3), source)
        for kind in ("mono", "dual", "glossary")
    ]
    out = tmp_path / "outputs"
    for index in range(3):
        saved = publish_outputs(files, out, "论文" * 41 + "名")
        bases = {entry.filename.split(".")[0] for entry in saved}
        assert len(bases) == 1 and all(len(item.filename.encode()) <= 255 for item in saved)
        assert saved[-1].filename.endswith(".glossary.csv")
        if index:
            assert bases.pop().endswith(f"-{index}")
    assert len(list(out.iterdir())) == 9


def test_cache_maintenance_error_does_not_undo_success(tmp_path, monkeypatch):
    import sqlite3

    from pdftrans.sdk import DirectRunner

    monkeypatch.setattr(assets, "load_model", object)

    def execute(job, *_):
        job.paths.create()
        (job.paths.staging / "mono.pdf").write_bytes(b"new")
        return Result(
            status="completed", manifest=[Artifact(kind="mono", filename="mono.pdf", size=3)]
        )

    def unavailable(*_):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(runner, "execute", execute)
    with DirectRunner(config(), cache_file=tmp_path / "cache.db") as direct:
        monkeypatch.setattr(direct.resources.cache, "maintain", unavailable)
        monkeypatch.setattr(direct.resources.cache, "flush_hits", unavailable)
        result = direct.run("book.pdf", output_dir=tmp_path, options={"profile": "demo"})
        assert result.status == "completed"
    assert (tmp_path / "book.mono.pdf").read_bytes() == b"new"
